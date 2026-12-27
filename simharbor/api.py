"""Loopback HTTP envelope. Native and Docker frontends both call the same pinned peer."""

import base64
import contextlib
import hmac
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .common import encode, parse_json
from .errors import Failure, require

MAX_REQUEST = 1024 * 1024
MAX_RESPONSE = 16 * 1024 * 1024
STATIC = {
    "/studio.js": ("studio.js", "text/javascript; charset=utf-8"),
    "/studio.css": ("studio.css", "text/css; charset=utf-8"),
    "/ui.js": ("ui.js", "text/javascript; charset=utf-8"),
    "/panels.js": ("panels.js", "text/javascript; charset=utf-8"),
    "/debug.js": ("debug.js", "text/javascript; charset=utf-8"),
    "/touchrig.js": ("touchrig.js", "text/javascript; charset=utf-8"),
    "/motion.js": ("motion.js", "text/javascript; charset=utf-8"),
    "/motion.css": ("motion.css", "text/css; charset=utf-8"),
    "/motion-player.js": ("motion-player.js", "text/javascript; charset=utf-8"),
    "/motion-pixels.js": ("motion-pixels.js", "text/javascript; charset=utf-8"),
    "/motion-verdict.js": ("motion-verdict.js", "text/javascript; charset=utf-8"),
    "/motion-diff.js": ("motion-diff.js", "text/javascript; charset=utf-8"),
    "/motion-player.css": ("motion-player.css", "text/css; charset=utf-8"),
    "/motion-template.txt": ("motion-comparison.html", "text/plain; charset=utf-8"),
    "/review.js": ("review.js", "text/javascript; charset=utf-8"),
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/mark.svg": ("mark.svg", "image/svg+xml"),
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' blob:; media-src blob:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)
VIDEO = re.compile(r"/v1/video/([0-9a-f]{32}\.mp4)")
MOTION_VIDEO = re.compile(r"motion/(ios|android|harmony)/([0-9a-f]{32})")
CHUNK = 512 * 1024
PROOF = re.compile(r"/v1/proof/([1-9][0-9]?)/([12]-[A-Za-z0-9][A-Za-z0-9_-]{0,39})")
REVIEW = re.compile(r"/v1/review/([0-9a-f]{32})")
CAPTURE = re.compile(r"/v1/capture/([0-9a-f]{32}\.png)")


def image(session, resource):
    from . import assignment, devices

    if resource == "/v1/frame.jpg":
        return session.frame()
    capture = CAPTURE.fullmatch(resource)
    proof = PROOF.fullmatch(resource)
    annotation = REVIEW.fullmatch(resource)
    state = session.state()
    if capture:
        base = devices.path_for(session.name) / "captures"
        file = base / capture[1]
    elif annotation and "task" in session.scopes:
        from . import review

        base = review.folder(state, annotation[1])
        file = base / "screen.png"
    elif proof and "task" in session.scopes:
        base = assignment.directory(state)
        file = base / proof[1] / proof[2] / "screen.png"
    else:
        raise Failure("NOT_FOUND", "No such resource.", 3)
    require(file.resolve() == file and file.is_file() and file.stat().st_size <= 10 * 1024 * 1024, "image")
    payload = file.read_bytes()
    require(payload.startswith(b"\x89PNG\r\n\x1a\n"), "png")
    return payload


def recording(session, path, offset):
    from . import devices

    match = VIDEO.fullmatch(path) if type(path) is str else None
    require(match and type(offset) is int and offset >= 0 and offset % CHUNK == 0, "video chunk")
    state = session.state()
    file = devices.path_for(state["name"]) / "captures" / match[1]
    if file.resolve() != file or not file.is_file():
        raise Failure("VIDEO_UNAVAILABLE", "Recording is missing or still being captured.", 3)
    size = file.stat().st_size
    require(offset < size, "video offset")
    with file.open("rb") as stream:
        require(stream.read(8)[4:] == b"ftyp", "MP4")
        stream.seek(offset)
        data = stream.read(CHUNK)
    return {"ok": True, "chunk": base64.b64encode(data).decode(), "size": size}


def execute(session, request):
    """Do not accept instance identifiers, paths or commands supplied by the gateway."""
    try:
        require(type(request) is dict, "request")
        if set(request) == {"video", "offset"}:
            return recording(session, request["video"], request["offset"])
        if set(request) == {"resource"}:
            require(type(request["resource"]) is str, "resource")
            data = image(session, request["resource"])
            return {"ok": True, "image": base64.b64encode(data).decode()}
        require(
            set(request) <= {"op", "args", "requestId"}
            and type(request.get("op")) is str
            and type(request.get("args", {})) is dict,
            "request",
        )
        data = session.call(request["op"], request.get("args", {}), request.get("requestId"))
        return {"ok": True, "data": data}
    except Failure as exc:
        return {"ok": False, "error": exc.public(), "exitCode": exc.exit_code}
    except Exception:
        return {
            "ok": False,
            "error": {
                "code": "LOCAL_ERROR",
                "message": "Worker error. Check the local session.",
                "written": "unknown",
            },
            "exitCode": 4,
        }


class Server(ThreadingHTTPServer):
    request_queue_size = 16

    def __init__(self, address, token, peer, public_port=None, local=None):
        self.local = local
        self.secret = ("Bearer " + token).encode()
        self.peer = peer
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(address, Request)
        self.host = "127.0.0.1:" + str(public_port or self.server_port)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(12)
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Request(BaseHTTPRequestHandler):
    server_version = "SimHarbor"
    sys_version = ""

    def log_message(self, *args):
        # URLs, request bodies, logs and tokens stay off stdout.
        pass

    def reply(self, status, data, mime="application/json"):
        if not isinstance(data, bytes):
            data = encode(data).encode()
        self.begin(status, len(data), mime)
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(data)

    def begin(self, status, size, mime, digest=None):
        self.send_response(status)
        for key, value in (
            ("Content-Type", mime),
            ("Content-Length", str(size)),
            ("Cache-Control", "no-store"),
            ("Referrer-Policy", "no-referrer"),
            ("Content-Security-Policy", CSP),
            ("X-Content-Type-Options", "nosniff"),
            ("X-Frame-Options", "DENY"),
            ("Cross-Origin-Resource-Policy", "same-origin"),
        ):
            self.send_header(key, value)
        if digest:
            self.send_header("ETag", f'"{digest}"')
        self.end_headers()

    def send_video(self):
        offset = 0
        size = None
        while size is None or offset < size:
            result = self.server.peer({"video": self.path, "offset": offset})
            if not result["ok"]:
                if size is None:
                    self.reply(404, result)
                return
            if size is None:
                size = result["size"]
                self.begin(200, size, "video/mp4")
            data = base64.b64decode(result["chunk"])
            if result["size"] != size or len(data) != min(CHUNK, size - offset):
                return
            self.wfile.write(data)
            offset += len(data)

    def check(self, private=True):
        host = self.server.host
        if self.headers.get_all("Host") != [host] or self.headers.get_all("Origin", ["http://" + host]) != [
            "http://" + host
        ]:
            self.reply(
                403, {"ok": False, "error": {"code": "ORIGIN_DENIED", "message": "Use the local console URL."}}
            )
            return False
        auth = self.headers.get("Authorization", "").encode()
        if private and not hmac.compare_digest(auth, self.server.secret):
            self.reply(
                401, {"ok": False, "error": {"code": "AUTH_REQUIRED", "message": "Reconnect from the Mac CLI."}}
            )
            return False
        return True

    def send_result(self, request):
        result = self.server.peer(request)
        if not result["ok"]:
            code = {1: 422, 2: 400, 3: 409, 4: 502}.get(result.get("exitCode"), 400)
            return self.reply(code, result)
        if "image" in result:
            kind = "image/jpeg" if self.path.endswith(".jpg") else "image/png"
            return self.reply(200, base64.b64decode(result["image"]), kind)
        return self.reply(200, result)

    def local_request(self, payload=None):
        tools = self.server.local
        try:
            if self.path == "/local/features":
                return self.reply(200, {"ok": True, "data": tools.features() if tools else {}})
            if tools is None:
                raise Failure("UNAVAILABLE", "Start a native console with local tools enabled.", 3)
            if payload is not None:
                return self.reply(200, {"ok": True, "data": tools.call(payload)})
            if self.path == "/local/android.png":
                return self.reply(200, tools.screen(), "image/png")
            platform = self.path.removeprefix("/local/").removesuffix(".mp4")
            with tools.movie_stream(platform) as (size, digest, chunks):
                self.begin(200, size, "video/mp4", digest)
                try:
                    for chunk in chunks:
                        self.wfile.write(chunk)
                except (OSError, Failure, ValueError):
                    self.close_connection = True
        except Failure as exc:
            # Command output and paths belong to the local terminal.
            error = {
                "code": exc.code,
                "message": str(exc)
                if exc.code not in ("IO_ERROR", "COMMAND_FAILED", "TOOL_MISSING", "TIMEOUT")
                else "Host tool failed. Check the local build log.",
            }
            return self.reply(409 if exc.exit_code == 3 else 400, {"ok": False, "error": error})
        except (OSError, ValueError):
            return self.reply(
                502,
                {
                    "ok": False,
                    "error": {"code": "LOCAL_ERROR", "message": "Check the local device and its toolchain."},
                },
            )

    def do_GET(self):
        if not self.check(self.path not in STATIC):
            return
        if self.path in STATIC:
            filename, mime = STATIC[self.path]
            return self.reply(200, (Path(__file__).parent / "web" / filename).read_bytes(), mime)
        if self.path in ("/local/features", "/local/android.png", "/local/android.mp4", "/local/ios.mp4"):
            return self.local_request()
        if (
            self.path.startswith("/local/")
            and self.path.endswith(".mp4")
            and MOTION_VIDEO.fullmatch(self.path[7:-4])
        ):
            return self.local_request()
        if VIDEO.fullmatch(self.path):
            with contextlib.suppress(BrokenPipeError, ConnectionResetError, TimeoutError):
                self.send_video()
            return
        if self.path == "/v1/frame.jpg" or any(p.fullmatch(self.path) for p in (PROOF, CAPTURE, REVIEW)):
            return self.send_result({"resource": self.path})
        return self.reply(404, {"ok": False, "error": {"code": "NOT_FOUND", "message": "Unknown resource."}})

    def do_POST(self):
        if not self.check():
            return
        if self.path not in ("/v1/call", "/local/action"):
            return self.reply(404, {"ok": False, "error": {"code": "NOT_FOUND", "message": "Use /v1/call."}})
        size = self.headers.get("Content-Length", "")
        if (
            self.headers.get_content_type() != "application/json"
            or self.headers.get("Transfer-Encoding")
            or self.headers.get_all("Content-Length") != [size]
            or not re.fullmatch(r"[0-9]{1,8}", size)
            or not 1 <= int(size) <= MAX_REQUEST
        ):
            return self.reply(
                400, {"ok": False, "error": {"code": "INVALID_BODY", "message": "Expected bounded JSON."}}
            )
        try:
            request = parse_json(self.rfile.read(int(size)))
            require(type(request) is dict and "op" in request and "console" not in request, "call")
        except Failure as exc:
            return self.reply(400, {"ok": False, "error": exc.public()})
        if self.path == "/local/action":
            return self.local_request(request)
        return self.send_result(request)
