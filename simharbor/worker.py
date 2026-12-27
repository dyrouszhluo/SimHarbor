"""Per-instance broker for stateful XCTest, LLDB and TouchRig sessions across CLI calls."""

import contextlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import ios_touchrig
from .common import encode, parse_json, write_json
from .devices import load, path_for
from .errors import Failure, require
from .runtime import installed, require_alive, symbol_command, target
from .touchrig.debugger import Debugger, validate
from .video import Capture
from .workspace import workspace
from .xcui import XCTest

DETACHED = {"state": "detached", "stopId": None}
MAX_MESSAGE = 2 << 20


def _read(connection):
    data = bytearray()
    while len(data) <= MAX_MESSAGE:
        part = connection.recv(65536)
        if not part:
            break
        data.extend(part)
        if data.endswith(b"\n"):
            return parse_json(data)
    raise Failure(
        "WORKER_PROTOCOL", "Local worker response interrupted. Check current state.", 4, written="unknown"
    )


def _write(connection, value):
    connection.sendall((encode(value) + "\n").encode())


def _connect(locator):
    if not locator.exists():
        return None
    path = Path(parse_json(locator.read_bytes())["socket"])
    if path.parent.parent != Path("/tmp") or not path.parent.name.startswith("shb-") or path.name != "rpc":
        raise Failure("WORKER_PROTOCOL", "Unexpected worker socket path.", 4)
    conn = socket.socket(socket.AF_UNIX)
    conn.settimeout(1)
    try:
        conn.connect(str(path))
        return conn
    except (FileNotFoundError, ConnectionRefusedError):
        conn.close()
        return None


def rpc(state, kind, **message):
    """Only call while holding the per-instance lock. Never replay an unconfirmed action."""
    root = path_for(state["name"])
    locator = root / "worker.json"
    conn = _connect(locator)
    if not conn:
        if kind in ("touchrig", "touchrig_status", "touchrig_runtime"):
            # Only launch can create a stream. Existing mailboxes and retained files are read locally.
            return None
        if kind == "video" and message["action"] == "status":
            return {"state": "idle"}
        if kind == "video" and message["action"] == "stop":
            raise Failure("NO_RECORDING", "No active recording here.", 3)
        if kind in ("close", "unbind") or (kind == "debug" and message["action"] in ("status", "detach")):
            return DETACHED.copy()
        if kind == "local" or kind == "debug" and message["action"] != "attach":
            raise Failure("DEBUGGER_NOT_ATTACHED", "Attach the debugger first.", 3)
        with (root / "worker.log").open("ab") as log:
            proc = subprocess.Popen(
                [sys.executable, "-m", "simharbor.worker", state["name"], state["id"]],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                cwd=Path(__file__).resolve().parent.parent,
                env={**os.environ, "SIMHARBOR_HOME": str(root.parent.parent)},
            )
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and proc.poll() is None:
            conn = _connect(locator)
            if conn:
                break
            time.sleep(0.04)
        if not conn:
            raise Failure("WORKER_UNAVAILABLE", "Cannot start the local worker. Check worker.log.", 3)
    with conn:
        try:
            conn.settimeout(425)
            _write(conn, {"instance": state["id"], "kind": kind, **message})
            response = _read(conn)
        except OSError:
            raise Failure(
                "WORKER_NO_RECEIPT", "Response lost. Observe before retrying.", 4, written="unknown"
            ) from None
    if "error" in response:
        fields = response["error"]
        raise Failure(fields.pop("code"), fields.pop("message"), response["exitCode"], **fields)
    return response["data"]


def debug(state, action="status", params=None):
    validate(action, {} if params is None else params)
    return rpc(state, "debug", action=action, params=params or {})


def require_running(status):
    if status["state"] == "stopped":
        raise Failure(
            "DEBUGGER_STOPPED",
            "Inspect the current stop, then continue before interacting.",
            3,
            debug=status,
            written="unknown",
        )


class Broker:
    def __init__(self, name, identity):
        self.name = name
        self.identity = identity
        self.recording = None
        self.ui = None
        self.debugger = None
        self.touchrig = None

    def unbind_touchrig(self, *, replaced=False):
        launch, self.touchrig = self.touchrig, None
        if launch:
            launch.close(replaced=replaced)

    def check_touchrig(self, state):
        launch = self.touchrig
        if launch:
            if launch.bound != ios_touchrig.generation(state):
                self.unbind_touchrig(replaced=True)
            elif launch.cancelled():
                launch.timeline.freeze("APP_EXITED")
                self.unbind_touchrig()

    def debugger_event(self, status):
        launch = self.touchrig
        if launch:
            launch.stream.set_paused(status["state"] == "stopped")
            launch.timeline.event("debugger." + status["state"], status)

    def status(self):
        return self.debugger.status() if self.debugger else DETACHED.copy()

    def close(self):
        self.unbind_touchrig()
        self.release_tools()

    def release_tools(self):
        if self.recording:
            with contextlib.suppress(Failure):
                self.recording.stop()
            self.recording = None
        if self.debugger:
            self.debugger.close()
            self.debugger = None
        if self.ui:
            self.ui.close()
            self.ui = None

    def handle(self, request):
        require(request.get("instance") == self.identity, "session identity")
        kind = request["kind"]
        state = load(self.name, self.identity)
        if kind == "close":
            self.close()
            return {"closed": True}
        if kind == "unbind":
            self.unbind_touchrig()
            if self.ui:
                self.ui.close()
                self.ui = None
            return {"unbound": True}
        self.check_touchrig(state)
        if kind in ("touchrig_launch", "touchrig_status", "touchrig", "touchrig_runtime"):
            return ios_touchrig.handle(self, state, request)
        if kind == "video":
            action = request["action"]
            if action == "start":
                if self.recording and not self.recording.done.is_set():
                    raise Failure("RECORDING_ACTIVE", "Stop the active recording first.", 3)
                self.recording = Capture(state, request.get("maxSeconds", 60))
            if action == "stop":
                if not self.recording or request["recordingId"] != self.recording.key:
                    raise Failure("NO_RECORDING", "Recording identity does not match.", 3)
                return self.recording.stop()
            return self.recording.status() if self.recording else {"state": "idle"}
        if kind == "local":
            if not self.debugger or self.status()["state"] != "stopped":
                raise Failure("DEBUGGER_NOT_STOPPED", "Pause or break before inspecting.", 3)
            if self.status()["stopId"] != request["stopId"]:
                raise Failure("STALE_STOP", "Re-read debug status before inspecting.", 3)
            pid, _ = target(state)
            require(pid == self.debugger.pid, "attached process")
            if request["command"] is not None:
                return self.debugger.local_command(request["command"])
            return self.debugger.local_expression(request["expression"], request["stopId"])
        if kind == "debug":
            op = request["action"]
            if not self.debugger:
                if op in ("status", "detach"):
                    return DETACHED.copy()
                if op != "attach":
                    raise Failure("DEBUGGER_NOT_ATTACHED", "Attach the debugger first.", 3)
                pid, executable = target(state)
                meta = installed(state)
                params = {}
                if state["config"].get("workspaceRef"):
                    params["workspace_job"] = True
                if meta.get("builder") == "bazel":
                    params["relative_sources"] = True
                    if meta.get("dsym"):
                        params["load_symbols"] = symbol_command(meta["dsym"])
                self.debugger = Debugger(workspace(state), pid, executable, self.debugger_event, **params)
            try:
                result = self.debugger.invoke(op, request["params"])
            finally:
                if op == "detach" or self.status()["state"] in ("error", "exited"):
                    self.debugger.close()
                    self.debugger = None
            return result
        require(kind == "ui", "worker request")
        require_running(self.status())
        require_alive(state)
        # XCUIApplication can retain the previous PID across cold launches. Rebind before the first
        # action on a new PID. Retrying the action after a lost receipt could deliver it twice.
        if self.ui and (
            self.ui.pid != installed(state).get("pid")
            or self.ui.bundle != installed(state)["bundleId"]
            or not self.ui.process
            or self.ui.process.poll() is not None
        ):
            self.ui.close()
            self.ui = None
        if not self.ui:
            self.ui = XCTest(state)
        try:
            command = request["command"]
            with ios_touchrig.trace(self.touchrig, command["action"], command):
                return self.ui.execute(command, lambda: require_running(self.status()))
        except (OSError, Failure) as exc:
            if isinstance(exc, Failure) and exc.code == "DEBUGGER_STOPPED":
                raise
            if not isinstance(exc, Failure) or exc.code in ("UI_NO_RECEIPT", "BRIDGE_START", "INVALID_JSON"):
                self.ui.close(failed=True)
                self.ui = None
            raise

    def serve(self):
        root = path_for(self.name)
        locator = root / "worker.json"
        folder = Path(tempfile.mkdtemp(prefix="shb-", dir="/tmp"))
        path = folder / "rpc"
        try:
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(path))
                server.listen(8)
                write_json(locator, {"socket": str(path), "pid": os.getpid()})
                last_request = time.monotonic()
                while True:
                    idle = 900 if self.debugger else 180
                    server.settimeout(2 if self.touchrig else idle)
                    try:
                        connection, _ = server.accept()
                    except socket.timeout:
                        if not self.touchrig:
                            return
                        try:
                            self.check_touchrig(load(self.name, self.identity))
                        except (Failure, OSError):
                            return
                        # Keep the authenticated app connected across CLI invocations, but let
                        # an absent or pre-stream SDK expire like an ordinary idle worker.
                        if time.monotonic() - last_request >= idle:
                            if not self.touchrig or not self.touchrig.stream.connected:
                                return
                            self.release_tools()
                            last_request = time.monotonic()
                        continue
                    with connection:
                        connection.settimeout(5)
                        request = {}
                        try:
                            request = _read(connection)
                            result = {"data": self.handle(request)}
                        except Failure as exc:
                            result = {"error": exc.public(), "exitCode": exc.exit_code}
                        except (KeyError, ValueError, OSError, TypeError):
                            result = {
                                "error": {
                                    "code": "WORKER_IO",
                                    "message": "Worker communication interrupted.",
                                    "written": "unknown",
                                },
                                "exitCode": 4,
                            }
                        last_request = time.monotonic()
                        stopping = request.get("kind") == "close" and "data" in result
                        if stopping:
                            locator.unlink(missing_ok=True)
                        with contextlib.suppress(OSError):
                            _write(connection, result)
                        if stopping:
                            return
        finally:
            self.close()
            with contextlib.suppress(OSError, Failure):
                if parse_json(locator.read_bytes())["socket"] == str(path):
                    locator.unlink()
            shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    os.umask(0o077)
    load(sys.argv[1], sys.argv[2])
    Broker(sys.argv[1], sys.argv[2]).serve()
