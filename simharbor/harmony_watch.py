"""Animation Watch for an explicitly selected HarmonyOS debug bundle, HDC API 15+."""

import contextlib
import re

from vendor.touchrig.apploop.session_protocol import SessionError, digest

from . import animation, watch_session
from .common import home, mkdir
from .contract import schema, validate
from .errors import Failure, require

DESCRIPTIONS = {
    **{"motion" if k == "motion" else "watch." + k: v for k, v in animation.DESCRIPTIONS.items()},
    "watch.animate": "Trigger a registered MotionLab scene in the current recording.",
}
WRITES = {"watch.start", "watch.stop", "watch.animate"}
BASE = "data/storage/el2/base/files/"


def inputs(action):
    fields = animation.inputs(action.removeprefix("watch."))
    if action not in WRITES:
        return fields
    return schema(
        {**fields["properties"], "requestId": {"type": "string", "pattern": "^[a-f0-9]{32}$"}}, fields["required"]
    )


def directory(target, bundle):
    root = mkdir(mkdir(mkdir(home()) / "harmony") / "animation-watch")
    return root / digest([target, bundle])


class HarmonyProbe:
    def __init__(self, device):
        self.device = device

    def shell(self, *args):
        return self.device._command("shell", "-b", self.device.bundle, *args, timeout=6)

    def status(self):
        self.device._foreground()
        pid = self.device._command("shell", "pidof", self.device.bundle)
        if not pid.isdecimal():
            raise Failure("APP_NOT_RUNNING", "Launch the HarmonyOS Debug app first.", 3)
        return {"connected": True, "processInstance": digest([self.device.target, self.device.bundle, pid])}

    def exists(self, name, limit):
        stat = self.shell("stat", "-c", "%F:%s", BASE + name)
        if "No such file" in stat or not stat:
            return False
        match = re.fullmatch(r"regular file:(\d{1,10})", stat)
        if match and not 0 < int(match[1]) <= limit:
            raise Failure("WATCH_FILE_INVALID", "Expected a bounded regular watch file.", 3)
        if not match:
            raise Failure("WATCH_FILE_UNAVAILABLE", "Check the Debug bundle and HDC sandbox access (API 15+).", 3)
        return True

    def remove(self, *names):
        with contextlib.suppress(Failure):
            self.shell("rm", "-f", *(BASE + name for name in names))

    def send(self, name, path):
        # HDC restricts mv inside the sandbox. The probe consumes only a complete
        # JSON object and removes it before dispatching one command.
        result = self.device._command("file", "send", "-b", self.device.bundle, path, BASE + name)
        if "FileTransfer finish" not in result:
            raise Failure("WATCH_NO_RECEIPT", "Cannot confirm transfer to the Debug app.", 3, written="unknown")

    def receive(self, name, path):
        limit = 4096 if name == watch_session._RESPONSE else animation.LIMIT
        data = self.shell("head", "-c", str(limit + 1), BASE + name).encode()
        require(0 < len(data) <= limit, "bounded watch response")
        path.write_bytes(data)


def execute(device, action, params, *, allow_writes=False):
    require(type(action) is str and action in DESCRIPTIONS, "HarmonyOS watch action")
    if action in WRITES and allow_writes is not True:
        raise Failure("FORBIDDEN", "This watch operation requires write access.", 3)
    validate(params, inputs(action))
    try:
        store = animation.Recordings(directory(device.target, device.bundle), "harmony")
        return watch_session.execute(HarmonyProbe(device), store, action.removeprefix("watch."), params)
    except SessionError as exc:
        raise Failure(exc.code, str(exc), exc.exit_code) from None
    except OSError:
        raise Failure("SDK_IO", "Private HarmonyOS watch storage unavailable.", 4) from None
