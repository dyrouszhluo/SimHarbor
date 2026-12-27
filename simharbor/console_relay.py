"""Bounded stdio transport for the paired console. Only the Mac owns devices and files."""

import base64
import contextlib
import os
import re
import secrets
import threading
import time

from .api import CHUNK, MOTION_VIDEO
from .errors import Failure, require


class HostConsole:
    """The Linux side cannot choose paths, serials, callbacks, model commands or an app."""

    def __init__(self, local):
        require(not local.codex, "model CLI requires the native console")
        self.local = local
        self.lock = threading.Lock()
        self.opened = {}

    def close(self):
        with self.lock:
            for _, stream in self.opened.values():
                stream.close()
            self.opened.clear()

    def _open(self, platform):
        require(type(platform) is str, "movie platform")
        match = MOTION_VIDEO.fullmatch(platform)
        require(match or platform in ("ios", "android"), "movie platform")
        with self.lock:
            for key, (start, stream) in list(self.opened.items()):
                if time.monotonic() - start > 90:
                    self.opened.pop(key)
                    stream.close()
            if len(self.opened) >= (3 if match else 2):
                raise Failure("BUSY", "Finish an earlier movie download.", 3)
            # Keep an independent descriptor for the verified bytes even after
            # the export or screen_file context exits.
            with contextlib.ExitStack() as handles:
                if match:
                    with self.local.screen_file(*match.groups()) as (verified, digest):
                        size = os.fstat(verified.fileno()).st_size
                        stream = handles.enter_context(os.fdopen(os.dup(verified.fileno()), "rb"))
                else:
                    with self.local.exported(platform) as (file, digest):
                        stream = handles.enter_context(file.open("rb"))
                        size = file.stat().st_size
                key = secrets.token_hex(16)
                self.opened[key] = time.monotonic(), stream
                handles.pop_all()
                return {"handle": key, "size": size, "sha256": digest}

    def _request(self, req):
        action = req["console"]
        if req == {"console": "features"}:
            return self.local.features()
        if req == {"console": "screen"}:
            return {"png": base64.b64encode(self.local.screen()).decode("ascii")}
        if action == "action" and req.keys() == {"console", "payload"}:
            payload = req["payload"]
            require(type(payload) is dict and payload.get("op") != "codex.plan", "paired action")
            return self.local.call(payload)
        if action == "open" and req.keys() == {"console", "platform"}:
            return self._open(req["platform"])
        if action in ("chunk", "close") and req.keys() == {"console", "handle"}:
            key = req["handle"]
            require(type(key) is str and re.fullmatch("[0-9a-f]{32}", key), "movie handle")
            with self.lock:
                require(key in self.opened, "active movie handle")
                _, stream = self.opened[key]
                if action == "close":
                    del self.opened[key]
                    stream.close()
                    return {}
                self.opened[key] = time.monotonic(), stream
                return {"chunk": base64.b64encode(stream.read(CHUNK)).decode("ascii")}
        raise Failure("INVALID_ARGUMENT", "Invalid paired console request.")

    def __call__(self, req):
        try:
            return {"ok": True, "data": self._request(req)}
        except Failure as exc:
            message = "Check the paired app and local worker."
            if exc.code in ("INVALID_ARGUMENT", "BUSY", "UNAVAILABLE", "DOCUMENT_CHANGED", "TRANSFER_LIMIT"):
                message = str(exc)
            return {"ok": False, "error": {"code": exc.code, "message": message}, "exitCode": exc.exit_code}
        except Exception:
            return {
                "ok": False,
                "error": {"code": "LOCAL_ERROR", "message": "Check the paired app and local worker."},
                "exitCode": 4,
            }


class RemoteConsole:
    """No SDK, subprocess, paths or adb connections are needed inside the image."""

    def __init__(self, peer):
        self.peer = peer

    def _request(self, action, **fields):
        message = self.peer({"console": action, **fields})
        if not message["ok"]:
            error = message["error"]
            raise Failure(error["code"], error["message"], message.get("exitCode", 3))
        return message["data"]

    def features(self):
        return self._request("features")

    def call(self, request):
        return self._request("action", payload=request)

    def screen(self):
        return base64.b64decode(self._request("screen")["png"], validate=True)

    @contextlib.contextmanager
    def movie_stream(self, platform):
        info = self._request("open", platform=platform)
        key = info["handle"]

        def chunks():
            remaining = info["size"]
            while remaining:
                piece = base64.b64decode(self._request("chunk", handle=key)["chunk"], validate=True)
                if len(piece) != min(CHUNK, remaining):
                    raise OSError("Truncated movie")
                remaining -= len(piece)
                yield piece

        try:
            yield info["size"], info["sha256"], chunks()
        finally:
            with contextlib.suppress(Failure):
                self._request("close", handle=key)
