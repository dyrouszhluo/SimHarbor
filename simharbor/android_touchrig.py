"""Bind TouchRig's authenticated Android stream to an existing private SimHarbor AVD."""

import contextlib
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

from vendor.touchrig.apploop import (
    android_inspect,
    android_sdk,
    android_stream,
    runtime_contract,
    stream_query,
    trace_tools,
)
from vendor.touchrig.apploop.extension_api import Fault
from vendor.touchrig.apploop.session_protocol import SessionError, private_directory

from . import android_watch, animation, rig
from .android_monitor import identity
from .common import encode, parse_json, write_json
from .contract import integer, schema, string, validate
from .errors import Failure, require

_ID = {**string(minimum=32, limit=32), "pattern": "^[a-f0-9]{32}$"}
_CURSOR = {"after": integer(0, 2**53 - 1), "processInstance": _ID, "timeoutMs": integer(0, 5000)}
_PAGE = schema({"after": _CURSOR["after"], "limit": integer(1, 100)})
_REQUEST = {"requestId": _ID}
INPUTS = {
    "inspect": schema(android_inspect._ANDROID_FIELDS, ["kind"]),
    "runtime.inspect": schema({}),
    "runtime.perform": schema({"name": string(limit=64), "args": {"type": "object"}, **_REQUEST}, ["name"]),
    "runtime.mock": schema(
        {"endpoint": string(limit=64), "outcome": string("success", "http-500", "timeout", "clear"), **_REQUEST},
        ["endpoint", "outcome"],
    ),
    "runtime.reset": schema(_REQUEST),
    "stream.status": schema({}),
    "stream.snapshot": schema({}),
    "stream.changes": schema({**_CURSOR, "limit": integer(1, 20)}),
    "stream.wait": schema(
        {**_CURSOR, "where": {"type": "object", "maxProperties": 1}},
        ["after", "processInstance", "where"],
    ),
    "stream.connect": schema({}),
    "stream.disconnect": schema({}),
    "timeline.list": _PAGE,
    "timeline.explain": schema({"actionId": _ID}, ["actionId"]),
    "timeline.incident": _PAGE,
    "diagnostics": schema({"checkpointId": _ID, "pid": integer(1, 2**31 - 1), "limit": integer(1, 20)}),
    "diagnostics.checkpoint": schema({}),
}
WRITES = frozenset(
    {
        "watch.start",
        "watch.stop",
        "runtime.perform",
        "runtime.mock",
        "runtime.reset",
        "stream.connect",
        "stream.disconnect",
        "diagnostics.checkpoint",
    }
)
DESCRIPTIONS = {
    "inspect": "Read process, screen, storage, database, network or push from the connected Android Debug SDK. File paths are app-relative.",
    "runtime.inspect": "Ask the running Android Debug SDK for registered state, actions and endpoints.",
    "runtime.perform": "Run a registered Debug action with exact arguments from actionSpecs.",
    "runtime.mock": "Configure a registered endpoint in the Android app's test transport.",
    "runtime.reset": "Reset only registered test fixtures, logs and mock state.",
    "stream.connect": "Connect the bound opted-in Debug process to a private authenticated stream.",
    "stream.disconnect": "Close this AVD's stream and its own reverse mapping.",
    "stream.status": "Inspect Android RuntimeKit connectivity, freshness and process instance.",
    "stream.snapshot": "Read the latest projected Android SDK snapshot. Check freshness and seq.",
    "stream.changes": "Read changes after a seq in the same processInstance. Resync on gap.",
    "stream.wait": 'Wait for a new publication matching one equality, e.g. {"storage.muted":true}. Check matched and gap.',
    "timeline.list": "Page through projected Android actions, SDK events and lifecycle changes.",
    "timeline.explain": "Look up an actionId and distinguish explicit traces from inferred links.",
    "timeline.incident": "Read retained evidence around the latest Android stream incident, if present.",
    "diagnostics": "Read bounded app-attributed Android crash and ANR evidence. Check missing buffers.",
    "diagnostics.checkpoint": "Mark this Android package and boot before reproducing a failure.",
}


for _query, _help in animation.DESCRIPTIONS.items():
    _op = "motion" if _query == "motion" else "watch." + _query
    _inputs = animation.inputs(_query)
    if _op in WRITES:
        _inputs = schema({**_inputs["properties"], **_REQUEST}, _inputs["required"])
    INPUTS[_op] = _inputs
    DESCRIPTIONS[_op] = _help + " Android UI thread, dp. Check source for sampling phase. No display timing."


def register(actions):
    parser = actions.add_parser("touchrig", help="Control the bound Debug app's authenticated RuntimeKit stream")
    parser.add_argument("operation", choices=["enable", "disable", *INPUTS])
    parser.add_argument(
        "params", nargs="?", default="{}", metavar="JSON", help="Operation parameters as a JSON object"
    )


def set_enabled(device, enabled):
    """Only local provisioning may grant SDK access. Never exposed as a remote action."""
    require(type(enabled) is bool and device.state, "Android TouchRig binding")
    if enabled:
        device.state["touchrig"] = True
    else:
        device.state.pop("touchrig", None)
    write_json(device.file, device.state)


def handle(device, args):
    from . import android

    op, params = args.operation, parse_json(args.params)
    if op not in ("enable", "disable"):
        return execute(device, op, params, allow_writes=True)
    require(params == {}, "no arguments")
    if op == "enable":
        set_enabled(device, True)
        return android.launch(device, install=True)
    if device.state.get("touchrig") is True:
        if device.running():
            disconnect(device)
            device.command("shell", "am", "force-stop", "--user", "0", device.state["package"])
        set_enabled(device, False)
    return {"touchrig": False}


def _paths(device):
    home = device.base / "touchrig"
    folder = android_stream._directory(home, device.serial, device.state["package"], None)
    # Refuse symlinks or public intermediate directories before reading any session credential.
    for path in (home, folder.parent.parent, folder.parent, folder):
        if not path.exists() and not path.is_symlink():
            break
        try:
            private_directory(path)
        except SessionError as error:
            raise Failure(error.code, str(error), error.exit_code) from None
    return home, folder


@contextlib.contextmanager
def trace(device, action, **fields):
    """Record only projected UI fields. Optional telemetry never replays or blocks an input on error."""
    if device.state.get("touchrig") is not True:
        yield {}
        return
    try:
        home, _ = _paths(device)
    except (Failure, OSError):
        yield {"traceUnavailable": True}
        return
    target = home, device.serial, device.state["package"], None
    event = trace_tools.target_trace(*target, "trace_begin", action=action, **fields)
    action_id = event.get("actionId")
    if not action_id:
        yield event
        return
    try:
        yield {"actionId": action_id}
    except Exception as error:
        trace_tools.target_trace(
            *target, "trace_finish", actionId=action_id, ok=False, code=getattr(error, "code", "UNKNOWN")
        )
        raise
    else:
        trace_tools.target_trace(*target, "trace_finish", actionId=action_id, ok=True)


def _worker(device, action, params):
    """Only the isolated child runs the upstream code that issues ADB commands."""
    reader, writer = socket.socketpair()
    with reader, writer:
        reader.settimeout(45 if action == "diagnostics" else 25)
        root = Path(__file__).resolve().parents[1]
        # Never pass console secrets or unrelated Android/ADB overrides to a detached worker.
        env = {k: os.environ[k] for k in ("PATH", "TMPDIR", "LANG") if k in os.environ}
        child = subprocess.Popen(
            [sys.executable, "-B", "-m", "simharbor.android_touchrig_worker", str(writer.fileno())],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=root,
            env={**env, **device.env},
            start_new_session=True,
            pass_fds=(writer.fileno(),),
        )
        writer.close()
        threading.Thread(target=child.wait, daemon=True).start()
        request = {
            "home": str(device.root.parent),
            "binding": identity(device),
            "action": action,
            "params": params,
        }
        reader.sendall(encode(request).encode() + b"\n")
        with reader.makefile("rb") as source:
            raw = source.readline(65537)
        if not raw or len(raw) > 65536:
            raise Failure("ANDROID_STREAM_UNAVAILABLE", "No response from the private Android worker.", 3)
        response = parse_json(raw)
        if "error" in response:
            error = response["error"]
            raise Failure(error["code"], error["message"], response.get("exitCode", 3))
        return response["stream"]


def disconnect(device):
    if device.state.get("touchrig") is True:
        _, folder = _paths(device)
        if any((folder / name).exists() for name in (".endpoint", ".mapping", ".link")):
            return _worker(device, "disconnect", {})
    return {"state": "disconnected", "connected": False}


def _connect(device, folder):
    if (folder / ".endpoint").is_file():
        try:
            current = android_stream._contact(folder, "read", {"operation": "status"})
            if current["connected"]:
                return current
        except SessionError as error:
            if error.code != "SESSION_UNAVAILABLE":
                raise
    disconnect(device)
    return _worker(device, "connect", {})


def _validate(op, params):
    require(type(op) is str and op in INPUTS, "Android TouchRig operation")
    validate(params, INPUTS[op])
    category, _, operation = op.partition(".")
    if category == "inspect":
        rig.validate("android.touchrig.inspect", params)
    if op == "runtime.perform":
        require(params["name"] != android_watch.ACTION, "use watch.start / watch.stop")
    if category == "runtime":
        body = {k: v for k, v in params.items() if k != "requestId"}
        runtime_contract.validate_params("runtime", operation, body)
    if category == "stream":
        stream_query.validate_query({"operation": operation, **params}, android=True)
    return category, operation


def _dispatch(device, op, params):
    category, operation = _validate(op, params)
    home, folder = _paths(device)
    if category in ("watch", "motion"):

        def trigger():
            device.check()
            if not (folder / ".endpoint").is_file():
                raise Failure("ANDROID_STREAM_UNAVAILABLE", "Connect the opted-in Android Debug app first.", 3)
            try:
                return _runtime(device, home, folder, "perform", {"name": android_watch.ACTION})
            except (Fault, SessionError) as error:
                if error.code == "UNKNOWN_ACTION":
                    raise Failure(
                        "WATCH_UNAVAILABLE", "Include the Android Debug AnimationWatch probe.", 3
                    ) from None
                raise Failure(error.code, str(error), error.exit_code) from None

        return android_watch.execute(
            device, operation or category, params, lambda: _dispatch(device, "stream.status", {}), trigger
        )
    if category == "diagnostics":
        device.check()
        return _worker(device, "diagnostics", {"checkpoint": True} if operation else params)
    if category == "timeline":
        if not folder.is_dir():
            raise Failure("TIMELINE_NOT_FOUND", "Connect the app's Debug stream first.", 3)
        query = {"operation": operation, **params}
        if (folder / ".endpoint").is_file():
            try:
                return android_stream._contact(folder, "timeline", query)
            except SessionError as error:
                if error.code != "SESSION_UNAVAILABLE":
                    raise
        return trace_tools.read(folder, query)
    device.check()
    if op == "stream.disconnect":
        return disconnect(device)
    if op == "stream.connect":
        return _connect(device, folder)
    if not (folder / ".endpoint").is_file():
        if op == "stream.status":
            return {"connected": False, "state": "disconnected", "freshness": "unknown"}
        raise Failure("ANDROID_STREAM_UNAVAILABLE", "Connect the opted-in Android Debug app first.", 3)
    if category == "stream":
        return android_stream._contact(folder, "read", {"operation": operation, **params})
    if category == "inspect":
        return android_stream._contact(folder, "inspect", params)
    return _runtime(device, home, folder, operation, params)


def _runtime(device, home, folder, operation, params):
    body = dict(params)
    packet = {"id": body.pop("requestId", secrets.token_hex(16)), "action": operation, "params": body}
    if operation == "inspect":
        return android_stream.rpc(folder, packet)
    # Preserve the upstream durable receipt/tombstone. A lost reply must never fall back to a mailbox write.
    try:
        result = android_sdk._exchange(
            home, device.serial, device.state["package"], None, packet, stream_only=True
        )
    except (Fault, SessionError) as error:
        if error.code not in (
            "SDK_NO_RECEIPT",
            "SESSION_UNAVAILABLE",
            "ANDROID_RUNTIME_UNCONFIRMED",
            "ACTION_FAILED",
        ):
            raise
        raise Failure(
            error.code,
            "Outcome unknown. Inspect Android app state before another action.",
            error.exit_code,
            written="unknown",
            requestId=packet["id"],
        ) from None
    except (OSError, sqlite3.Error):
        raise Failure(
            "SDK_IO", "Cannot confirm the Android action receipt.", 4, written="unknown", requestId=packet["id"]
        ) from None
    return {"requestId": packet["id"], **result}


def execute(device, op, params, *, allow_writes=False):
    if device.state.get("touchrig") is not True:
        raise Failure(
            "SDK_DISABLED", "Enable TouchRig locally with android up --touchrig or android touchrig enable.", 3
        )
    if type(op) is str and op in WRITES and allow_writes is not True:
        raise Failure("FORBIDDEN", "This Android TouchRig operation requires write access.", 3)
    try:
        reply = _dispatch(device, op, params)
        snapshot = reply.get("snapshot") if isinstance(reply, dict) else None
        if isinstance(snapshot, dict):
            if isinstance(snapshot.get("actionSpecs"), dict):
                snapshot["actionSpecs"].pop(android_watch.ACTION, None)
            if isinstance(snapshot.get("actions"), list):
                snapshot["actions"] = [name for name in snapshot["actions"] if name != android_watch.ACTION]
        return reply
    except (Fault, SessionError) as error:
        code = "INVALID_ARGUMENT" if error.code == "INVALID_ARGUMENTS" else error.code
        raise Failure(code, str(error), error.exit_code) from None
    except (OSError, sqlite3.Error):
        raise Failure("SDK_IO", "Private Android TouchRig transport or storage unavailable.", 4) from None
