"""Allowlisted local console operations. No client-selected hosts, files, apps or commands."""

import contextlib
import fcntl
import re
import time
from pathlib import Path

from . import android, android_touchrig
from .android_device import Device
from .common import mkdir
from .errors import Failure, require


class AndroidConsole:
    def __init__(self, home: Path, movie=None):
        if movie is not None:
            android.check_movie(movie)
        self.movie = movie
        self.home = Path(home).expanduser().resolve()
        device = Device(self.home)
        self.identity = self._identity(device)
        self.apk_only = "apkDigest" in device.state
        self.touchrig_enabled = device.state.get("touchrig") is True

    @staticmethod
    def _identity(device):
        if not device.state:
            raise Failure("NOT_FOUND", "Run android up before opening the console.", 3)
        return tuple(device.state.get(k) for k in ("avd", "project", "package", "apkDigest", "module"))

    @contextlib.contextmanager
    def _device(self):
        # Use the CLI lock without changing SIMHARBOR_HOME in a threaded HTTP server.
        with (mkdir(self.home / "locks") / "android").open("a") as lock:
            deadline = time.monotonic() + 1.5
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise Failure("BUSY", "Another Android operation is in progress.", 3) from None
                    time.sleep(0.05)
            device = Device(self.home)
            if self.identity != self._identity(device):
                raise Failure("UNOWNED_DEVICE", "Android instance changed. Reopen the console.", 3)
            yield device

    def status(self):
        with self._device() as device:
            full = device.status()
            result = {k: full[k] for k in ("state", "avd", "serial", "package")}
            result.update(width=0, height=0, foreground=False)
            if full["state"] == "booted":
                result["width"], result["height"] = android.dimensions(device)
                try:
                    android.foreground(device)
                    result["foreground"] = True
                except Failure as exc:
                    if exc.code != "APP_NOT_FOREGROUND":
                        raise
            return result

    def screen(self):
        with self._device() as device:
            return android.screen(device)

    def check_binding(self):
        with self._device() as device:
            device.check()

    def import_movie(self, snapshot):
        """Host-only snapshot. Never dispatch a client-supplied path through action()."""
        with self._device() as device:
            device.check()
            try:
                result = android.media(device, snapshot)
                name = result.get("name") if isinstance(result, dict) else None
                require(
                    isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.mp4", name),
                    "imported filename",
                )
                return name
            except (Failure, OSError):
                # An adb failure may occur after the push, during indexing.
                raise Failure("MEDIA_UNCONFIRMED", "Check the Android media library.", 3) from None

    def touchrig(self, op: str, params: dict, *, allow_writes=False):
        """Host opt-in is captured at console creation and checked again for every request."""
        if not self.touchrig_enabled:
            raise Failure("SDK_DISABLED", "Enable TouchRig locally and reopen this Android console.", 3)
        with self._device() as device:
            return android_touchrig.execute(device, op, params, allow_writes=allow_writes)

    def action(self, op: str, params: dict):
        require(type(op) is str and type(params) is dict, "console action")
        if op == "tap":
            require(set(params) == {"x", "y"} and all(type(v) is int for v in params.values()), "tap coordinates")
        elif op == "swipe":
            require(
                {"x1", "y1", "x2", "y2"} <= set(params) <= {"x1", "y1", "x2", "y2", "duration"},
                "swipe parameters",
            )
        elif op == "logs":
            require(set(params) <= {"lines"} and type(params.get("lines", 100)) is int, "log lines")
        else:
            require(
                not params and op in ("build", "run", "test", "launch", "back", "tree", "verify", "pull"),
                "console operation",
            )
        with self._device() as device:
            if op in ("run", "launch"):
                return android.launch(device, install=op == "run")
            if op in ("build", "test"):
                return android.build(device, test=op == "test")
            if op == "logs":
                return android.logs(device, params.get("lines", 100))
            if op == "tree":
                return android.tree(device)
            if op == "verify":
                project = Path(device.state["project"])
                flow = project / "flow.json"
                require(
                    flow.is_file() and flow.resolve().parent == project and not flow.is_symlink(),
                    "project flow.json",
                )
                return android.verify(device, flow)
            if op == "pull":
                require(self.movie is not None, "configured movie")
                return android.artifact(device, filename=self.movie)
            if op == "swipe":
                return android.swipe(device, **params)
            if op == "tap":
                x, y = params["x"], params["y"]
                width, height = android.dimensions(device)
                return android.tap_point(device, x, y, width, height)
            android.foreground(device)
            device.command("shell", "input", "keyevent", "KEYCODE_BACK")
            return {"sent": True}
