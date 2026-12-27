"""Private subprocess adapter for the pinned TouchRig Android worker and diagnostics.

Only this child changes upstream transport routing. A threaded console can serve different
homes concurrently without ever mutating its own ADB environment or the upstream modules.
"""

import socket
import sys
from contextlib import suppress
from pathlib import Path

from vendor.touchrig.apploop import android_diagnostics, android_stream, android_stream_worker, android_wire
from vendor.touchrig.apploop.extension_api import Fault
from vendor.touchrig.apploop.session_protocol import SessionError, private_directory

from .android_device import Device
from .android_monitor import identity
from .common import encode, parse_json
from .errors import Failure, require


class PrivateTransport:
    """Keep upstream timeouts, output caps and stdin-only enrollment, pin every invocation."""

    def __init__(self, device, command):
        self.home = device.root.parent
        self.binding = identity(device)
        self.adb = str(device.paths["adb"].resolve())
        self.command = command

    def __call__(self, argv, **kwargs):
        try:
            device = Device(self.home)
            if device.state.get("touchrig") is not True or identity(device) != self.binding:
                raise Failure("UNOWNED_DEVICE", "Android registration changed.", 3)
            # Diagnostic discovery uses only the server's one-device inventory.
            if argv[0] != self.adb or not (argv[1:3] == ["-s", device.serial] or argv[1:] == ["devices", "-l"]):
                raise Failure("UNOWNED_DEVICE", "Unbound Android transport.", 3)
            device.check()
        except (Failure, OSError):
            raise Fault("UNOWNED_DEVICE", "Cannot verify the private emulator and adb server.", 3) from None
        return self.command([self.adb, "-P", str(device.state["serverPort"]), *argv[1:]], **kwargs)


def _serve(parent, home, serial, package):
    folder = android_stream._directory(home, serial, package, None)
    for path in (folder.parent.parent, folder.parent, folder):
        private_directory(path, create=True)
    with android_stream._ownership(home, serial, package):
        worker = android_stream_worker.Worker(home, serial, package, None)
        try:
            worker.run(parent)
        finally:
            with suppress(Fault, SessionError, OSError):
                android_stream_worker._release_mapping(folder, serial)
            (folder / ".link").unlink(missing_ok=True)
            (folder / ".endpoint").unlink(missing_ok=True)


def _dispatch(parent, request):
    device = Device(Path(request["home"]))
    require(device.state.get("touchrig") is True and list(identity(device)) == request["binding"], "binding")
    action = request["action"]
    home = private_directory(device.base / "touchrig", create=True)
    serial, package = device.serial, device.state["package"]
    # android_wire.adb resolves command at call time. Bind once before the worker opens any
    # listener. No process-global patch is installed in the CLI, MCP or gateway processes.
    android_wire.command = PrivateTransport(device, android_wire.command)
    if action == "connect":
        _serve(parent, home, serial, package)
        return
    if action == "disconnect":
        return android_stream.disconnect(home, serial, package, None)
    require(action == "diagnostics", "worker operation")
    args = {**request["params"], "serial": serial, "package": package, "allowDevice": True}
    return android_diagnostics.handle("android_diagnostics", args, None, home)


def main(fd):
    with socket.socket(fileno=fd) as parent:
        parent.settimeout(5)
        try:
            with parent.makefile("rb") as source:
                request = parse_json(source.readline(16385))
            response = {"stream": _dispatch(parent, request)}
        except (SessionError, Fault) as error:
            response = {"error": {"code": error.code, "message": str(error)}, "exitCode": error.exit_code}
        except (OSError, Failure, ValueError):
            response = {"error": {"code": "SDK_IO", "message": "Cannot start the private Android transport."}}
        if parent.fileno() >= 0:
            with suppress(OSError):
                parent.sendall(encode(response).encode() + b"\n")


if __name__ == "__main__":
    main(int(sys.argv[1]))
