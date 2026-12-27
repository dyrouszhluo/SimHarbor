"""One authenticated Debug SDK listener per opted-in Simulator app launch."""

import contextlib
import os
import stat
import time
from pathlib import Path

from vendor.touchrig.apploop import (
    inspect_app,
    runtime_stream,
    session_protocol,
    stream_query,
    timeline,
    trace_tools,
    watch_store,
)

from . import devices, ios_watch, runtime, watch_format
from .common import encode
from .errors import Failure, require

_OPERATIONS = {f"touchrig.{name}": name for name in ("stream", "inspect", "watch", "timeline")}
_TRACE = {"tap": "tap", "point": "tapPoint", "drag": "swipe", "swipe": "swipe", "runtime": "runtime"}


def recording_dir(state) -> Path:
    """Instance-private root for watch/<recordingId>.jsonl and timeline.json."""
    return devices.path_for(state["name"])


@contextlib.contextmanager
def trace(launch, action, args):
    """Pass only supported event types to TouchRig's symbol and argument filters."""
    if not launch or action not in _TRACE:
        yield None
        return
    identity = launch.timeline.begin(_TRACE[action], args)
    try:
        yield identity
    except (session_protocol.SessionError, Failure, OSError) as exc:
        launch.timeline.finish(identity, ok=False, code=getattr(exc, "code", "WORKER_ERROR"))
        raise
    else:
        launch.timeline.finish(identity, ok=True)


def generation(state):
    """Compare both the installation and the launch. PID alone is reusable."""
    app = state.get("installed") or {}
    return [state["udid"], *(app.get(k) for k in ("bundleId", "buildId", "binary", "started", "pid", "identity"))]


def _enabled(state):
    return "runtime" in state["config"].get("touchrig", [])


def _unavailable():
    return Failure("SDK_UNAVAILABLE", "Launch a simulator Debug build with TouchRig RuntimeKit enabled.", 3)


@contextlib.contextmanager
def _errors():
    try:
        yield
    except session_protocol.SessionError as exc:
        details = {"written": "unknown"} if exc.code in ("SDK_NO_RECEIPT", "DEBUGGER_STOPPED") else {}
        code = "INVALID_ARGUMENT" if exc.code == "INVALID_ARGUMENTS" else exc.code
        raise Failure(code, str(exc), exc.exit_code, **details) from None
    except OSError:
        raise Failure("SDK_IO", "The Debug SDK session is unavailable or unsafe.", 4) from None


def availability(state):
    """Do not start a worker, touch the app or query a recording to discover capabilities."""
    from .worker import rpc

    live = connected = stored = traced = False
    if _enabled(state):
        with contextlib.suppress(Failure, OSError):
            if (state.get("installed") or {}).get("pid"):
                status = rpc(state, "touchrig_status", generation=generation(state)) or {}
                live = status.get("state") == "connected"
                connected = status.get("processInstance") is not None
        with contextlib.suppress(Failure, OSError):
            root = recording_dir(state)
            traced = (root / timeline.CHECKPOINT).is_file()
            folder = root / "watch"
            stored = not folder.is_symlink() and folder.is_dir() and any(folder.glob("*.jsonl"))
    return {
        "touchrig.stream": connected,
        "touchrig.inspect": live,
        "touchrig.watch": live or stored,
        "touchrig.timeline": connected or traced,
    }


def _validated(state, op, args):
    require(
        type(op) is str and op in _OPERATIONS and type(args) is dict and "sessionId" not in args,
        "TouchRig operation",
    )
    options = dict(args)
    region = watch_format.pop_region(options, args.get("operation")) if op == "touchrig.watch" else {}
    checked = session_protocol.validate(_OPERATIONS[op], {"sessionId": state["id"], **options})
    checked.update(region)
    del checked["sessionId"]
    return checked


def invoke(state, op, args):
    from .worker import rpc

    with _errors():
        checked = _validated(state, op, args)
        if not _enabled(state):
            raise Failure("SDK_DISABLED", "Opt in to runtime in simharbor.json first.", 3)
        stored = op == "touchrig.watch" and checked["operation"] in watch_store.READS
        if not stored and op != "touchrig.timeline":
            runtime.target(state)
        if op == "touchrig.watch" and checked["operation"] == "start":
            from .watch_session import start_interval

            interval = start_interval.get()
            if interval is not None:
                before = time.monotonic()
        else:
            interval = None
        reply = rpc(state, "touchrig", op=op, args=checked, generation=generation(state))
        if interval is not None:
            interval[:] = [before, time.monotonic()]
        if reply is not None:
            return reply
        if op == "touchrig.timeline":
            return trace_tools.read(recording_dir(state), checked)
        if stored:
            return ios_watch.query(recording_dir(state), checked)
        raise _unavailable()


def _mailbox_stamp(docs):
    """A reused data container can still contain the previous process's ready.json."""
    with contextlib.suppress(OSError):
        with runtime._mailbox(docs, "runtime") as box:
            info = os.stat("ready.json", dir_fd=box, follow_symlinks=False)
            if stat.S_ISREG(info.st_mode):
                return info.st_dev, info.st_ino, info.st_mtime_ns
    return None


class Launch:
    """The broker owns this object and all stream secrets. Only the launched child gets the key."""

    exit_error = None  # inspect_app.control also calls cancelled() between process samples.

    def __init__(self, state):
        self.directory = recording_dir(state)
        self.docs = runtime.container(state, "data") / "Documents"
        info = self.docs.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise Failure("SDK_IO", "The app Documents directory is unsafe.", 4)
        self.docs_identity = info.st_dev, info.st_ino
        self.previous_mailbox = _mailbox_stamp(self.docs)
        self.watch_id = None
        self.bundle = runtime.installed(state)["bundleId"]

    def start(self, state, options):
        self.resources = contextlib.ExitStack()
        try:
            self.timeline = self.resources.enter_context(timeline.Timeline(self.directory))
            self.stream = self.resources.enter_context(
                runtime_stream.RuntimeStream(
                    "ios",
                    self.bundle,
                    on_state=self.timeline.observe,
                    on_disconnect=self.timeline.runtime_disconnected,
                )
            )
            result = runtime._launch(state, **options, stream=self.stream)
            self.pid, self.executable = runtime.target(state)
            self.identity = runtime.installed(state)["identity"]
            self.bound = generation(state)
            self.stream.bind_pid(self.pid)
            return {"result": result, "installed": runtime.installed(state)}
        except BaseException:
            self.resources.close()
            raise

    def cancelled(self):
        try:
            return (
                not runtime.alive(self.pid) or list(runtime._identity(self.pid, self.executable)) != self.identity
            )
        except (Failure, OSError):
            return True

    def close(self, *, replaced=False):
        try:
            if self.watch_id and not replaced:
                ended = self.cancelled()
                if not ended:
                    with contextlib.suppress(session_protocol.SessionError, OSError):
                        self.stream.watch("stop", {"recordingId": self.watch_id}, timeout=1)
                with contextlib.suppress(session_protocol.SessionError, OSError):
                    watch_store.collect(self.directory, self.docs, self.docs_identity, finished_only=not ended)
        finally:
            self.resources.close()

    def ready(self, timeout, *, allow_mailbox=False):
        """Wait through initial hello and debugger resume, never downgrade an authenticated connection."""
        deadline = time.monotonic() + timeout
        while True:
            status = self.stream.status()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if status.get("staleReason") == "resuming":
                    raise Failure(
                        "SDK_UNAVAILABLE",
                        "Timed out waiting for main-thread progress after debugger resume.",
                        3,
                    )
                if status["state"] == "disconnected":
                    raise Failure("SDK_UNAVAILABLE", "The Debug SDK stream did not reconnect.", 3)
                raise _unavailable()
            if status["state"] == "paused":
                raise Failure("DEBUGGER_STOPPED", "Continue the current debugger stop first.", 3)
            if status["connected"] and status.get("staleReason") != "resuming":
                return remaining
            if self.cancelled():
                raise Failure("APP_NOT_RUNNING", "The bound simulator process exited.", 3)
            if status["processInstance"] is None and allow_mailbox:
                stamp = _mailbox_stamp(self.docs)
                if stamp and stamp != self.previous_mailbox:
                    return None
            time.sleep(min(0.04, remaining))

    def execute(self, request):
        if request["kind"] == "touchrig_runtime":
            remaining = self.ready(request["timeout"], allow_mailbox=True)
            if remaining is None:
                return None
            args = {"operation": request["action"], "params": request["params"]}
            with trace(self, "runtime", args) as identity:
                return self.stream.request(
                    identity, request["action"], request["params"], timeout=remaining, trace_id=identity
                )
        op, args = request["op"], request["args"]
        if op == "touchrig.timeline":
            return trace_tools.read(self.directory, args, self.timeline)
        if op == "touchrig.stream":
            return stream_query.query(self.stream, args)
        if op == "touchrig.watch":
            if args["operation"] not in watch_store.READS:
                self.ready(5)
            result = ios_watch.control(self, args)
            if result.get("state") == "finished" and result["recordingId"] == self.watch_id:
                self.watch_id = None
            return result
        require(op == "touchrig.inspect", "TouchRig operation")
        self.ready(5)
        return inspect_app.control(self, args)


def handle(broker, state, request):
    """Handle a private worker request while the caller holds the instance lock."""
    kind = request["kind"]
    if not _enabled(state) or request["generation"] != generation(state):
        raise Failure("TARGET_MISMATCH", "The installed app or its launch changed.", 3)
    with _errors():
        if kind == "touchrig_launch":
            broker.unbind_touchrig()
            launch = Launch(state)
            response = launch.start(state, request["options"])
            broker.touchrig = launch
            return response
        launch = broker.touchrig
        if launch is None:
            return None
        if kind == "touchrig_status":
            return launch.stream.status()
        if kind == "touchrig":
            request["args"] = _validated(state, request["op"], request["args"])
        response = launch.execute(request)
        try:
            body = encode(response).encode("utf-8")
        except (ValueError, RecursionError):
            raise Failure("SDK_INVALID", "The Debug SDK returned invalid data.", 4) from None
        if launch.stream.key.encode() in body:
            raise Failure("SDK_INVALID", "The Debug SDK returned unsafe data.", 4)
        return response
