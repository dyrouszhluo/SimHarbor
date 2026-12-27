"""Authenticated, single-owner Workspace service. Bind only to a private transport."""

import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import cloud_access as access
from . import cloud_queue, cloud_store
from .cloud_client import MAX_JSON
from .cloud_dispatch import dispatch
from .common import encode, parse_json
from .errors import Failure, require
from .workspace_store import FILE_LIMIT


def initialize(owner=None):
    access.init(owner)
    cloud_store.init()
    cloud_queue.init()


class _Handler(BaseHTTPRequestHandler):
    server_version = "SimHarbor"
    sys_version = ""

    def setup(self):
        self.request.settimeout(30)
        super().setup()

    def log_message(self, *args):
        # Never put request paths, source, credentials or receipts in Docker logs.
        pass

    def _send(self, status, body, content="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _request(self):
        access.allow("Origin" not in self.headers and "Sec-Fetch-Site" not in self.headers)
        keys = self.headers.get_all("Authorization", [])
        if len(keys) != 1 or not keys[0].startswith("Bearer "):
            raise Failure("AUTH_FAILED", "Use one bearer credential.", 3)
        key = keys[0][7:]
        policy = access.authenticate(key)
        sizes = self.headers.get_all("Content-Length", [])
        require(len(sizes) == 1 and re.fullmatch("[0-9]{1,9}", sizes[0]), "content length")
        require("Transfer-Encoding" not in self.headers and "Content-Encoding" not in self.headers, "raw request")
        size = int(sizes[0])
        blob = re.fullmatch(r"/v1/objects/([a-f0-9]{64})", self.path)
        if blob:
            access.allow(policy["role"] == "owner")
            limit, content = FILE_LIMIT, "application/octet-stream"
        else:
            require(self.path == "/v1/rpc", "service path")
            limit = {"agent": 3 << 20, "owner": 16 << 20, "worker": MAX_JSON}[policy["role"]]
            content = "application/json"
        require(self.headers.get_all("Content-Type", []) == [content] and size <= limit, "body type and size")
        # Serialize large uploads on small development VMs while leases and reads stay live.
        large = size > (1 << 20)
        if large and not self.server.upload.acquire(timeout=20):
            raise Failure("BUSY", "Upload slot busy. Try again.", 3)
        try:
            raw = self.rfile.read(size)
            require(len(raw) == size, "complete body")
            policy = access.authenticate(key)
            if blob:
                return cloud_store.store_object(blob[1], raw)
            return dispatch(policy, parse_json(raw))
        finally:
            if large:
                self.server.upload.release()

    def do_POST(self):
        try:
            result = self._request()
            if isinstance(result, bytes):
                self._send(200, result, "application/octet-stream")
            else:
                self._send(200, encode({"ok": True, "data": result}).encode())
        except Failure as exc:
            status = {
                "AUTH_FAILED": 401,
                "ACCESS_DENIED": 403,
                "STALE_WORKSPACE": 409,
                "MERGE_CONFLICT": 409,
                "LEASE_LOST": 409,
                "BUSY": 503,
            }.get(exc.code, 400)
            self._send(status, encode({"ok": False, "error": exc.public(), "exitCode": exc.exit_code}).encode())
        except (TypeError, ValueError, OverflowError, RecursionError):
            self._send(400, b'{"ok":false,"error":{"code":"INVALID_ARGUMENT","message":"Invalid arguments."}}')
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception as exc:
            print("Workspace operation failed:", type(exc).__name__, file=sys.stderr)
            self._send(500, b'{"ok":false,"error":{"code":"INTERNAL","message":"Service error."}}')


class Server(ThreadingHTTPServer):
    request_queue_size = 48

    def __init__(self, address):
        self.upload = threading.BoundedSemaphore(1)
        self._sweep = 0
        initialize()
        super().__init__(address, _Handler)

    def service_actions(self):
        if time.monotonic() >= self._sweep:
            self._sweep = time.monotonic() + 1
            try:
                cloud_queue.sweep()
            except Failure as exc:
                print("Lease recovery deferred:", exc.code, file=sys.stderr)

    def handle_error(self, request, client_address):
        # The peer can disconnect after sending a request. Do not log request contents.
        pass
