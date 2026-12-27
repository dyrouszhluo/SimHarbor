"""Shared, data-only RuntimeKit and virtual GATT wire contract.

A project registers symbols in its Debug build. The host independently projects
replies before returning them to an agent or caching a retry receipt.
"""
import json
import math
import re
import unicodedata

from .session_protocol import SessionError, invalid

OPERATIONS = {
    "runtime": ("inspect", "perform", "mock", "reset"),
    "gatt": ("inspect", "advertise", "scan", "connect", "read", "write",
             "subscribe", "notify", "disconnect", "reset"),
}
ENDPOINTS = ("success", "http-500", "timeout")
CHARACTERISTICS = ("2A37", "FFF1")
_STATES = ("idle", "advertising", "scanned", "connected")
_SYMBOL = re.compile(r"[A-Za-z0-9._-]{1,64}")
_TRACE_ID = re.compile(r"[0-9a-f]{32}")
_SENSITIVE = re.compile(
    r"password|passcode|passwd|credential|secret|bearer|token|cookie|authorization|"
    r"sessionid|e-?mail|phone|privatekey|api[-_]?key|accountid|userid|header|payload", re.I)


def _safe(value):
    return (type(value) is str and _SYMBOL.fullmatch(value) is not None
            and not _SENSITIVE.search(value) and not re.fullmatch(r"[0-9a-fA-F]{24,}", value))


def _byte(value):
    return type(value) is int and 0 <= value <= 255


def validate_params(channel, operation, params):
    if channel not in OPERATIONS or operation not in OPERATIONS[channel]:
        raise invalid("operation")
    if type(params) is not dict:
        raise invalid("params")
    if channel == "runtime" and operation == "perform":
        fields = params.get("args", {})
        if (set(params) <= {"name", "args"} and _safe(params.get("name"))
                and type(fields) is dict and len(fields) <= 16
                and all(_safe(k) and _safe(v) for k, v in fields.items())):
            return params
    elif channel == "runtime" and operation == "mock":
        if (set(params) == {"endpoint", "outcome"} and _safe(params["endpoint"])
                and params["outcome"] in (*ENDPOINTS, "clear")):
            return params
    elif channel == "gatt" and operation in ("read", "write", "subscribe", "notify"):
        if (params.get("characteristic") in CHARACTERISTICS
                and set(params) <= {"characteristic", "value"}
                and ("value" not in params or operation in ("write", "notify") and _byte(params["value"]))
                and (operation != "write" or "value" in params)):
            return params
    elif not params:
        return {}
    raise invalid("params")


def _require(valid):
    if not valid:
        raise SessionError("INVALID_SNAPSHOT", "The app returned an invalid Debug SDK snapshot.", 4)


def _count(value):
    return type(value) is int and 0 <= value < 2**53


def _fields(raw):
    _require(type(raw) is dict and len(raw) <= 64)
    return {key: value for key, value in raw.items() if _safe(key) and
            (type(value) is bool or type(value) is int and abs(value) < 2**53 or _safe(value))}


def _action_specs(raw, actions):
    """Keep only complete forms: one unsafe symbol drops that action's whole spec."""
    _require(type(raw) is dict and len(raw) <= 128)
    result = {}
    for action, spec in raw.items():
        _require(action in actions and type(spec) is dict
                 and all(type(values) is list and all(type(value) is str for value in values)
                         for values in spec.values()))
        # The SDK does not cap registrations. An oversized form must not cost the live state.
        if len(spec) > 16 or any(len(values) > 64 for values in spec.values()):
            continue
        if _safe(action) and all(_safe(name) and all(map(_safe, values)) for name, values in spec.items()):
            result[action] = {name: list(values) for name, values in spec.items()}
    return result


def _runtime(raw):
    login = raw.get("login")
    _require(type(login) is dict and login.get("status") in ("signed-out", "signed-in", "expired", "unknown"))
    alias, route = login.get("alias"), raw.get("route")
    network, logs, actions = raw.get("network"), raw.get("logs"), raw.get("actions")
    _require(type(network) is dict and len(network) <= 64 and type(logs) is list
             and len(logs) <= 100 and type(actions) is list and len(actions) <= 128)
    result = {"login": {"status": login["status"], "alias": alias if _safe(alias) else None},
              "route": route if _safe(route) else None, "storage": _fields(raw.get("storage")),
              "actions": [action for action in actions if _safe(action)], "network": {}, "logs": []}
    if "actionSpecs" in raw:  # Absent from older Debug SDKs.
        result["actionSpecs"] = _action_specs(raw["actionSpecs"], actions)
    for key, entry in network.items():
        _require(type(entry) is dict and entry.get("outcome") in (None, *ENDPOINTS)
                 and _count(entry.get("hits")) and _count(entry.get("misses")))
        if _safe(key):
            result["network"][key] = {k: entry.get(k) for k in ("outcome", "hits", "misses")}
    last = -1
    for row in logs:
        _require(type(row) is dict and _count(row.get("sequence")) and row["sequence"] > last
                 and row.get("level") in ("info", "warning", "error"))
        last = row["sequence"]
        if _safe(row.get("event")):
            log = {"sequence": last, "level": row["level"], "event": row["event"],
                   "fields": _fields(row.get("fields"))}
            trace_id = row.get("traceId")
            if type(trace_id) is str and _TRACE_ID.fullmatch(trace_id):
                log["traceId"] = trace_id
            result["logs"].append(log)
    return result


def _gatt(raw):
    chars, events = raw.get("characteristics"), raw.get("events")
    _require(raw.get("state") in _STATES and type(chars) is dict and set(chars) == set(CHARACTERISTICS)
             and type(events) is list and len(events) <= 32)
    result = {"state": raw["state"], "characteristics": {}, "events": []}
    for key, item in chars.items():
        _require(type(item) is dict and _byte(item.get("value")) and type(item.get("subscribed")) is bool
                 and type(item.get("properties")) is list and len(item["properties"]) <= 3
                 and all(x in ("read", "write", "notify") for x in item["properties"]))
        result["characteristics"][key] = {
            "name": "echo" if key == "FFF1" else "heart_rate", "value": item["value"],
            "subscribed": item["subscribed"], "properties": item["properties"],
        }
    for row in events:
        _require(type(row) is dict and _count(row.get("seq")) and row.get("state") in _STATES
                 and row.get("action") in OPERATIONS["gatt"]
                 and row.get("characteristic") in (None, *CHARACTERISTICS)
                 and (row.get("value") is None or _byte(row["value"])))
        result["events"].append({k: row[k] for k in ("seq", "state", "action", "characteristic", "value")
                                 if k in row})
    return result


_VIEW_NODES = 1500
_VIEW_BYTES = 512 * 1024
_VIEW_DEPTH = 100
_VIEW_TEXT = {"class": 200, "identifier": 240, "label": 120, "owner": 200, "resource": 240}
_VIEW_COLOR = re.compile(r"#[0-9A-F]{8}")
# The review store refuses metadata that looks like an inline image.
_IMAGE_PREFIXES = ("data:image/", "iVBORw0KGgo", "/9j/")


def _number(value, low, high):
    return type(value) in (int, float) and math.isfinite(value) and low <= value <= high


def _text(value, limit):
    return (type(value) is str and 0 < len(value) <= limit
            and not any(unicodedata.category(char) in ("Cc", "Cs") for char in value))


def _view_node(raw, index, width, height):
    _require(type(raw) is dict and {"index", "parent", "class", "bounds"} <= raw.keys())
    _require(type(raw["index"]) is int and raw["index"] == index)
    parent, bounds = raw["parent"], raw["bounds"]
    _require(parent is None or type(parent) is int and 0 <= parent < index)
    _require(type(bounds) is list and len(bounds) == 4)
    _require(all(_number(value, -1, limit + 1) for value, limit in zip(bounds, (width, height, width, height))))
    left, top = max(bounds[0], 0), max(bounds[1], 0)
    right, bottom = min(bounds[2], width), min(bounds[3], height)
    _require(left < right and top < bottom)
    node = {"index": index, "parent": parent, "bounds": [left, top, right, bottom]}
    for key, value in raw.items():
        if key in _VIEW_TEXT:
            _require(_text(value, _VIEW_TEXT[key]))
            if value.startswith(_IMAGE_PREFIXES):
                _require(key != "class")
                continue
        elif key == "alpha":
            _require(_number(value, 0, 1))
        elif key == "cornerRadius":
            _require(_number(value, 0, 100_000))
        elif key in ("backgroundColor", "textColor"):
            _require(type(value) is str and _VIEW_COLOR.fullmatch(value) is not None)
        elif key == "font":
            _require(type(value) is dict and value.keys() == {"name", "size"}
                     and _text(value["name"], 120) and not value["name"].startswith(_IMAGE_PREFIXES)
                     and _number(value["size"], 0, 10_000))
        else:
            _require(key in ("index", "parent", "bounds"))
            continue
        node[key] = value
    return node


def public_views(raw, *, unit, width, height):
    """Project an app-reported view tree onto one frame. Any malformed part drops all of it."""
    try:
        _require(type(raw) is dict and raw.keys() == {"unit", "width", "height", "truncated", "nodes"})
        _require(raw["unit"] == unit and type(raw["truncated"]) is bool)
        # The app and the frame must describe the same screen in the same orientation.
        _require(_number(raw["width"], width - 1, width + 1) and _number(raw["height"], height - 1, height + 1))
        _require(type(raw["nodes"]) is list and 0 < len(raw["nodes"]) <= _VIEW_NODES)
        nodes, ancestors = [], []
        for index, item in enumerate(raw["nodes"]):
            node = _view_node(item, index, width, height)
            while ancestors and ancestors[-1] != node["parent"]:
                ancestors.pop()
            _require(bool(ancestors) or node["parent"] is None)  # Preorder.
            ancestors.append(index)
            _require(len(ancestors) <= _VIEW_DEPTH + 1)
            nodes.append(node)
        result = {"source": "runtime", "unit": unit, "truncated": raw["truncated"], "nodes": nodes}
        _require(len(json.dumps(result, separators=(",", ":"))) <= _VIEW_BYTES)
        return result
    except (SessionError, TypeError, ValueError, OverflowError, RecursionError):
        return None


def public_snapshot(channel, snapshot):
    _require(type(snapshot) is dict and channel in OPERATIONS)
    return _runtime(snapshot) if channel == "runtime" else _gatt(snapshot)
