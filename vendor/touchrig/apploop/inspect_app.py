"""In-app inspection arguments, checks on what the app answers, process sampling and simulated push."""

import json
import math
import time

from .session_protocol import SessionError, invalid

_ALLOWED = {
    "process": {"samples", "intervalMs"}, "screen": {"views"}, "storage": {"key", "path", "offset", "limit"},
    "database": {"path", "sql", "limit"}, "network": {"after", "limit", "seq"}, "push": set(),
}
KINDS = tuple(_ALLOWED)
_HOST_ONLY = ("samples", "intervalMs")
_LIMITS = {"storage": 65536, "database": 200, "network": 100}
_MAX_WAIT_MS = 8000
_SAMPLING_SECONDS = 18  # Stays inside the client's control timeout.
_MAX_PUSH = 4096
_MAX_INT = 2**53 - 1


def _integer(low, high=_MAX_INT, **extra):
    return {"type": "integer", "minimum": low, "maximum": high, **extra}


def _string(limit, **extra):
    return {"type": "string", "minLength": 1, "maxLength": limit, **extra}


FIELDS = {
    "kind": {"type": "string", "enum": list(KINDS)},
    "views": {"type": "boolean", "description": "screen: include the view tree."},
    "key": _string(512, description="storage: one defaults key."),
    "path": _string(1024, description="storage, database: container-relative file."),
    "offset": _integer(0, description="storage path."),
    "limit": _integer(1, 65536, description="storage path: bytes. database sql: rows <=200. network: <=100."),
    "sql": _string(4096, description="database path: one read-only statement."),
    "after": _integer(0, description="network: nextAfter cursor."),
    "seq": _integer(0, description="network: one request with headers and bodies."),
    "samples": _integer(1, 20, default=1, description="process."),
    "intervalMs": _integer(100, 2000, default=250, description="process. Total wait <= 8000."),
}
DESCRIPTION = ("Read the running app's state through its Debug RuntimeKit (iOS Simulator). kind: process (memory, "
               "CPU), screen, storage, database, network, push. Narrow storage, database and network with their "
               "fields. Sensitive names are redacted by the app.")
PUSH_DESCRIPTION = ("Send a simulated push notification to the session app. sent does not mean shown or received; "
                    "read inspect push.")
PAYLOAD = {"type": "object", "properties": {"aps": {"type": "object"}}, "required": ["aps"],
           "description": "APNs payload, <=4096 bytes."}


def validate_query(args):
    """Accept only the fields that belong to the kind and its chosen form."""
    kind = args.get("kind")
    if kind not in KINDS:
        raise invalid("kind")
    options = args.keys() - {"sessionId", "kind"}
    if not options <= _ALLOWED[kind]:
        raise invalid("inspect options")
    for key in options:
        value, rule = args[key], FIELDS[key]
        if rule["type"] == "integer":
            valid = type(value) is int and rule["minimum"] <= value <= rule["maximum"]
        elif rule["type"] == "boolean":
            valid = type(value) is bool
        else:
            valid = type(value) is str and bool(value.strip()) and len(value) <= rule["maxLength"] and "\0" not in value
        if not valid:
            raise invalid(key)
    if kind == "storage" and ("key" in options and len(options) > 1
                              or options & {"offset", "limit"} and "path" not in options):
        raise invalid("storage options")
    if kind == "database" and ("sql" in options and "path" not in options or "limit" in options and "sql" not in options):
        raise invalid("database options")
    if kind == "network" and "seq" in options and len(options) > 1:
        raise invalid("network options")
    if "limit" in options and args["limit"] > _LIMITS[kind]:
        raise invalid("limit")
    if (args.get("samples", 1) - 1) * args.get("intervalMs", 250) > _MAX_WAIT_MS:
        raise invalid("samples and intervalMs")


def encode_push(payload):
    try:
        if type(payload) is not dict or type(payload.get("aps")) is not dict:
            raise ValueError
        data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        raise invalid("payload") from None
    if len(data) > _MAX_PUSH:
        raise invalid("payload")
    return data


# Shapes: a dict is an object with exactly these keys (or null), [shape, max] a list, a set an enum (or null).
_PROCESS = {
    "uptimeMs": "num", "thermal": {"nominal", "fair", "serious", "critical"}, "lowPower": "bool",
    "memory": {"footprintBytes": "num", "peakFootprintBytes": "num", "residentBytes": "num"},
    "cpu": {"percent": "num", "userMs": "num", "systemMs": "num", "threadCount": "num",
            "threads": [{"name": "str", "percent": "num"}, 10]},
}
_SCREEN = {
    "top": "str", "firstResponder": "str", "style": {"light", "dark"}, "textSize": "str", "orientation": "str",
    "size": ["num", 2],
    "controllers": [{"index": "num", "parent": "num", "class": "str", "title": "str",
                     "relation": {"root", "child", "presented"}, "visible": "bool"}, 200],
}
_ENCODING = {"utf8", "base64"}
_BODY = {"encoding": _ENCODING, "content": "str", "truncated": "bool"}
_REQUEST = {
    "seq": "num", "method": "str", "url": "str", "status": "num", "startedMs": "num", "durationMs": "num",
    "requestBytes": "num", "responseBytes": "num", "mime": "str", "error": "json",
    "state": {"running", "finished", "failed", "cancelled"},
}
_NOTE = {"id": "str", "title": "str", "body": "str", "userInfo": "json"}


def _shape(kind, params, platform):
    if kind == "process":
        if platform == "android":
            return {**_PROCESS, "memory": {**_PROCESS["memory"], "javaHeapBytes": "num", "nativeHeapBytes": "num"}}
        return _PROCESS
    if kind == "screen":
        return {**_SCREEN, "views": "json"} if params.get("views") else _SCREEN
    if kind == "storage":
        if "key" in params:
            return {"key": "str", "type": "str", "value": "json"}
        if "path" in params:
            return {"path": "str", "bytes": "num", "offset": "num", "encoding": _ENCODING, "content": "str",
                    "next": "num"}
        extra = ({"cacheBytes": "num"} if platform == "android" else
                 {"urlCache": {"memoryBytes": "num", "diskBytes": "num"}, "cookies": "num"})
        return {"defaults": [{"key": "str", "type": "str", "bytes": "num"}, 500],
                "files": [{"path": "str", "bytes": "num", "modifiedMs": "num"}, 1000], **extra}
    if kind == "database":
        if "sql" in params:
            return {"path": "str", "columns": ["str", 2000], "rows": [["json", 2000], 200], "truncated": "bool"}
        if "path" in params:
            return {"path": "str", "tables": [{"name": "str", "sql": "str", "rows": "num"}, 200]}
        return {"databases": [{"path": "str", "bytes": "num"}, 50]}
    if kind == "network":
        if "seq" in params:
            return {**_REQUEST, "requestHeaders": "json", "responseHeaders": "json",
                    "requestBody": _BODY, "responseBody": _BODY}
        return {"enabled": "bool", "requests": [_REQUEST, 100], "dropped": "num", "nextAfter": "num"}
    return {"authorization": {"notDetermined", "denied", "authorized", "provisional", "ephemeral"},
            "registered": "bool", "delivered": ("optional", [_NOTE, 50]), "pending": ("optional", [_NOTE, 50]),
            "received": [{"atMs": "num", "userInfo": "json"}, 50]}


def _fits(value, shape, depth=0):
    if type(shape) is tuple:  # A list the app may be unable to read.
        return value is None or _fits(value, shape[1])
    if type(shape) is list:
        return type(value) is list and len(value) <= shape[1] and all(_fits(item, shape[0]) for item in value)
    if shape == "json":
        if depth > 32:
            return False
        if type(value) is dict:
            return all(_fits(item, "json", depth + 1) for item in value.values())
        if type(value) is list:
            return all(_fits(item, "json", depth + 1) for item in value)
        return value is None or type(value) in (str, int, bool) or type(value) is float and math.isfinite(value)
    if value is None:
        return True
    if type(shape) is dict:
        extra = value.keys() - shape.keys() if type(value) is dict else None
        # A cut list is marked on the object that holds it.
        return (extra is not None and shape.keys() <= value.keys()
                and (not extra or extra == {"truncated"} and type(value["truncated"]) is bool)
                and all(_fits(value[key], rule) for key, rule in shape.items()))
    if type(shape) is set:
        return type(value) is str and value in shape
    if shape == "num":
        return type(value) in (int, float) and math.isfinite(value)
    return type(value) is (str if shape == "str" else bool)


def _views(raw, unit):
    if raw is None:
        return None
    from .runtime_contract import public_views
    try:
        result = public_views(raw, unit=unit, width=raw["width"], height=raw["height"])
    except (KeyError, TypeError):
        return None
    return None if result is None else {**raw, "nodes": result["nodes"]}


def validate_result(kind, params, result, platform="ios"):
    """The app is untrusted: keep only an answer of the documented shape, under its own field names."""
    if type(result) is not dict or not _fits(result, _shape(kind, params, platform)):
        raise SessionError("INSPECT_INVALID", "The app returned an invalid inspection result.", 4)
    if any(len(row.get("title") or "") > 480 for row in result.get("controllers", ()) if row):
        raise SessionError("INSPECT_INVALID", "The app returned an invalid inspection result.", 4)
    if "views" in result:
        return {**result, "views": _views(result["views"], "px" if platform == "android" else "pt")}
    return result


def _range(values):
    return {"first": values[0], "last": values[-1], "min": min(values), "max": max(values)} if values else None


def summarize(samples):
    footprint = [value for value in ((row["memory"] or {}).get("footprintBytes") for row in samples)
                 if value is not None]
    cpu = [value for value in ((row["cpu"] or {}).get("percent") for row in samples) if value is not None]
    return {"footprintBytes": _range(footprint),
            "cpuPercent": {"min": min(cpu), "max": max(cpu), "mean": round(sum(cpu) / len(cpu), 2)} if cpu else None}


def _pause(worker, seconds):
    end = time.monotonic() + seconds
    while True:
        if worker.exit_error or worker.cancelled():
            raise SessionError("SESSION_NOT_RUNNING", "The session is stopping.", 3)
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 0.1))


def control(worker, args, platform="ios"):
    """Run one inspection in the live session worker, off its main loop."""
    if worker.stream is None:
        raise SessionError("SDK_UNAVAILABLE", "No stream for this session.", 3)
    kind = args["kind"]
    params = {key: value for key, value in args.items() if key not in ("sessionId", "kind", *_HOST_ONLY)}
    deadline = time.monotonic() + _SAMPLING_SECONDS
    samples = []
    for index in range(args.get("samples", 1)):
        if index:
            _pause(worker, args.get("intervalMs", 250) / 1000)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SessionError("SDK_NO_RECEIPT", "The app answered too slowly to finish sampling.", 4)
        answer = worker.stream.inspect(kind, params, min(5, remaining))
        samples.append(validate_result(kind, params, answer, platform))
    return samples[0] if len(samples) == 1 else {"samples": samples, "summary": summarize(samples)}


def push(worker, args):
    from .device import DeviceError
    data = encode_push(args["payload"])
    if worker.device is None or worker.launch is None:
        raise SessionError("PUSH_FAILED", "The simulator app is unavailable.", 3)
    try:
        worker.device.verify_ownership()
        worker.device.push(worker.launch.bundle, data)
    except DeviceError as exc:
        if "not authorized" in str(exc):
            raise SessionError("PUSH_NOT_AUTHORIZED", "The app has no notification permission yet. Let it request "
                               "permission, then check authorization with inspect push.", 3) from None
        if "timed out" in str(exc):
            raise SessionError("PUSH_UNCONFIRMED", "The simulator did not confirm in time. The push may still arrive: "
                               "read inspect push before sending again.", 4) from None
        raise SessionError("PUSH_FAILED", "The simulator rejected the push notification.", 4) from None
    return {"sent": True}
