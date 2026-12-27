"""Judge animation watch recordings against small declarative specs.

The one rule: missing evidence is inconclusive, never passed.
"""

from contextlib import suppress
import json
import os
from pathlib import Path
import re
import stat
import time
import uuid

from . import motion
from .extension_api import Fault, tool
from .journey import _directory, _keys, _match, _pairs
from .runtime_contract import validate_params
from .session_protocol import SESSION_ID, SessionError

_NAME = r"[a-z0-9][a-z0-9-]{0,63}"
_SOURCE = Path(__file__).resolve().parent.parent
_BUNDLED_PARTS = ("examples", "motion")
_PROJECT_PARTS = ("apploop", "motion")
_FILE_LIMIT = 32 * 1024
_EPSILON = 1e-6
# Required and optional fields of each check besides id and type.
_CHECKS = {
    "moves": (("node", "channel", "minDelta"), ()),
    "noReversal": (("node", "channel"), ("tolerance",)),
    "maxOvershoot": (("node", "channel", "max"), ()),
    "noJump": (("node", "channel"), ()),
    "duration": (("node",), ("minMs", "maxMs")),
    "settles": (("node",), ()),
    "endsAt": (("node", "rect"), ("tolerance",)),
    "aligned": (("nodes",), ("tolerance", "offset")),
    "smooth": (("node", "maxMissed"), ()),
}


def _string(pattern, length=64):
    return {"type": "string", "pattern": pattern, "maxLength": length}


_SPEC = {"name": _string(_NAME), "sessionId": _string(SESSION_ID.pattern, 32),
         "bundled": {"type": "boolean", "description": "Use the bundled spec."}}
TOOLS = [
    tool("motion_list", "List project and bundled motion specs."),
    tool("motion_run", "Trigger a spec's animation in a live session, record it and judge it: passed, failed or "
         "inconclusive (evidence missing).",
         {**_SPEC, "repeat": {"type": "integer", "minimum": 1, "maximum": 10}}, ("name", "sessionId")),
    tool("motion_check", "Judge an existing watch recording against a spec without triggering anything.",
         {**_SPEC, "recordingId": _string(SESSION_ID.pattern, 32)}, ("name", "sessionId")),
]


# Spec loading

def _require(condition, location):
    if not condition:
        raise Fault("INVALID_MOTION_SPEC", f"Invalid motion spec at {location}.", 2)


def _text(value):
    return type(value) is str and bool(value.strip()) and len(value) <= 256 and value.isprintable()


def _number(value, low=-1e9, high=1e9):
    return type(value) in (int, float) and low <= value <= high


def _whole(value, low, high):
    return type(value) is int and low <= value <= high


def _check_spec(check, where):
    _require(type(check) is dict and type(check.get("type")) is str and check["type"] in _CHECKS, where + ".type")
    kind = check["type"]
    required, optional = _CHECKS[kind]
    for key in ("id", *required):
        _require(key in check, f"{where}.{key}")
    for key in check:
        _require(key in ("id", "type", *required, *optional), f"{where}.{key[:64]}")
    _require(_match(check["id"], r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"), where + ".id")
    for key, value in check.items():
        if key == "node":
            valid = _text(value)
        elif key == "nodes":
            valid = (type(value) is list and len(value) == 2 and all(map(_text, value))
                     and value[0] != value[1])
        elif key == "channel":
            # Jump detection has point-sized thresholds; other channels could never fail it.
            valid = value in (("x", "y", "w", "h") if kind == "noJump" else motion.CHANNELS)
        elif key == "minDelta":
            valid = _number(value) and value != 0
        elif key in ("max", "minMs", "maxMs"):
            valid = _number(value, 0)
        elif key == "tolerance":
            valid = _number(value, 0, 100)
        elif key == "offset":
            valid = type(value) is bool
        elif key == "maxMissed":
            valid = _whole(value, 0, motion.MAX_SAMPLES)
        elif key == "rect":
            valid = (type(value) is dict and bool(value) and set(value) <= set(motion.CHANNELS)
                     and all(map(_number, value.values())))
        else:
            continue
        _require(valid, f"{where}.{key}")
    if kind == "duration":
        _require("minMs" in check or "maxMs" in check, where + ".minMs")
        _require(check.get("minMs", 0) <= check.get("maxMs", 1e9), where + ".maxMs")


def _validate(data):
    _require(type(data) is dict, "top level")
    for key in ("version", "targets", "trigger", "checks"):
        _require(key in data, key)
    for key in data:
        _require(key in ("version", "targets", "trigger", "settleMs", "checks"), key[:64])
    _require(type(data["version"]) is int and data["version"] == 1, "version")
    targets = data["targets"]
    _require(type(targets) is list and 1 <= len(targets) <= 8 and all(map(_text, targets))
             and len(set(targets)) == len(targets), "targets")
    trigger = data["trigger"]
    _require(type(trigger) is dict and len(trigger) == 1 and set(trigger) <= {"action", "tap"}, "trigger")
    if "tap" in trigger:
        _require(_text(trigger["tap"]), "trigger.tap")
    else:
        action = trigger["action"]
        _require(_keys(action, ("name",), ("args",)), "trigger.action")
        try:
            validate_params("runtime", "perform", action)
        except SessionError:
            _require(False, "trigger.action")
    data.setdefault("settleMs", 1500)
    _require(_whole(data["settleMs"], 100, 5000), "settleMs")
    checks = data["checks"]
    _require(type(checks) is list and 1 <= len(checks) <= 32, "checks")
    seen = set()
    for index, check in enumerate(checks, 1):
        _check_spec(check, f"checks[{index}]")
        _require(check["id"] not in seen, f"checks[{index}].id")
        seen.add(check["id"])
    return data


def load_spec(project, name, bundled=False):
    root, parts = (_SOURCE, _BUNDLED_PARTS) if bundled else (Path(project).resolve(), _PROJECT_PARTS)
    try:
        with _directory(root, parts) as parent:
            fd = os.open(f"{name}.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                meta = os.fstat(stream.fileno())
                if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
                    raise OSError("Spec is not a regular file")
                content = stream.read(_FILE_LIMIT + 1)
    except OSError:
        raise Fault("MOTION_SPEC_NOT_FOUND", "The selected motion spec is unavailable.", 2) from None
    _require(len(content) <= _FILE_LIMIT, "file size")
    try:
        data = json.loads(content.decode("utf-8"), object_pairs_hook=_pairs)
    except (ValueError, RecursionError):
        raise Fault("INVALID_MOTION_SPEC", "The spec must be UTF-8 JSON with unique keys.", 2) from None
    return _validate(data)


def _names(root, parts):
    try:
        with _directory(root, parts) as parent, os.scandir(parent) as entries:
            return sorted(entry.name[:-5] for entry in entries
                          if entry.name.endswith(".json") and _match(entry.name[:-5], _NAME)
                          and entry.is_file(follow_symlinks=False))
    except FileNotFoundError:
        return []
    except OSError:
        raise Fault("MOTION_DIRECTORY_UNAVAILABLE", "Could not read the motion spec directory.", 2) from None


# Evaluation

class _Unknown(Exception):
    pass


def _find(rec, selector):
    # A leftover view of an earlier scene must not stand in for the new one.
    named = [n for n in rec.nodes.values()
             if n.identifier == selector or n.target is not None and rec.targets[n.target] == selector]
    if len(named) > 1:
        raise _Unknown("ambiguous node: %d recorded nodes match" % len(named))
    try:
        return motion._resolve(rec, selector)
    except motion.MotionError as exc:
        raise _Unknown(str(exc)[:300]) from None


class _Trace:
    """One node's presentation samples and whether they cover the whole movement."""

    def __init__(self, rec, selector):
        self.node = _find(rec, selector)
        series, = motion._series(rec, self.node)
        positions = [at for at, row in enumerate(series) if row[2] is not None]
        if not positions:
            raise _Unknown("no presentation geometry")
        self.rows = [series[at] for at in positions]
        self.times = [rec.points[row[0]][1] for row in self.rows]
        self.shown = [row[2] for row in self.rows]
        self.start, self.end = motion._motion(rec, series)
        self.moving = self.start is not None
        _, model, last = self.rows[-1]
        self.pending = {} if model is None else _apart(last, model)
        self.partial = None
        # A view's first frame or two may have no presentation yet; more than that hides movement.
        if (positions[0] > 2 or positions[-1] != len(series) - 1
                or positions[-1] - positions[0] != len(positions) - 1):
            self.partial = "presentation samples are missing"
        elif self.node.added == 0 and self.rows[0][1] is not None and _apart(self.shown[0], self.rows[0][1]):
            self.partial = "already moving when recording began"
        elif self.moving and not self.times[-1] > self.end:
            self.partial = "still moving at its last sample"
        elif model is None or self.pending:
            self.partial = "not at its target value at its last sample"

    def values(self, channel):
        values = [g[channel] for g in self.shown]
        if max(values) - min(values) <= motion._MOVED[channel]:
            raise _Unknown(channel + " did not change")
        return values


def _apart(shown, model):
    delta = {k: motion._difference(k, shown, model) for k in motion.CHANNELS}
    return {k: round(v, 2) for k, v in delta.items() if abs(v) > motion._HYSTERESIS[k]}


def _verdict(violated, partial):
    """For checks where one observed violation is already proof."""
    if violated:
        return "failed", None
    if partial:
        return "inconclusive", partial
    return "passed", None


def _complete(trace, passed):
    """For checks that need the whole movement to say anything."""
    if trace.partial:
        return "inconclusive", trace.partial
    return "passed" if passed else "failed", None


def _judge(rec, check):
    kind = check["type"]
    if kind == "aligned":
        return _aligned(rec, check)
    trace = _Trace(rec, check["node"])
    if kind != "endsAt" and not trace.moving:
        raise _Unknown("no motion")
    if kind == "moves":
        net, need = trace.shown[-1][check["channel"]] - trace.shown[0][check["channel"]], check["minDelta"]
        outcome, reason = _complete(trace, net * (1 if need > 0 else -1) >= abs(need) - _EPSILON)
        return outcome, reason, round(net, 2), need, trace.times[-1]
    if kind == "noReversal":
        values = trace.values(check["channel"])
        limit = check.get("tolerance", 0.5)
        net = values[-1] - values[0]
        if abs(net) > motion._HYSTERESIS[check["channel"]]:
            sign = 1 if net > 0 else -1
            best, worst, at = sign * values[0], 0.0, 0
            for index, value in enumerate(values):
                best = max(best, sign * value)
                if best - sign * value > worst:
                    worst, at = best - sign * value, index
        else:  # Went and came back.
            far = [abs(v - values[0]) for v in values]
            worst = max(far)
            at = far.index(worst)
        outcome, reason = _verdict(worst > limit + _EPSILON, trace.partial)
        return outcome, reason, round(worst, 2), limit, trace.times[at]
    if kind == "maxOvershoot":
        values = trace.values(check["channel"])
        net = values[-1] - values[0]
        if abs(net) <= motion._HYSTERESIS[check["channel"]]:
            raise _Unknown("no net change, so overshoot is undefined")
        past = [(1 if net > 0 else -1) * (v - values[-1]) for v in values]
        amount = max(0.0, max(past))
        outcome, reason = _complete(trace, amount <= check["max"] + _EPSILON)
        return outcome, reason, round(amount, 2), check["max"], trace.times[past.index(max(past))]
    if kind == "noJump":
        channel = check["channel"]
        trace.values(channel)
        jumps = motion._jumps(rec, [(row[0], at, row[2][channel]) for at, row in enumerate(trace.rows)], channel)
        outcome, reason = _verdict(bool(jumps), trace.partial)
        return (outcome, reason, jumps[0]["delta"] if jumps else 0, None,
                jumps[0]["atMs"] if jumps else None)
    if kind == "duration":
        length = round(trace.end - trace.start, 2)
        low, high = check.get("minMs"), check.get("maxMs")
        limit = {key: check[key] for key in ("minMs", "maxMs") if key in check}
        if high is not None and length > high:
            return "failed", None, length, limit, trace.end
        outcome, reason = _complete(trace, low is None or length >= low)
        return outcome, reason, length, limit, trace.end
    if kind == "settles":
        if trace.pending and trace.node.removed is None:
            return "failed", "unsettled at the end of the recording", trace.pending, None, trace.times[-1]
        outcome, reason = _verdict(False, trace.partial)
        return outcome, reason, round(trace.end, 2), None, trace.end
    if kind == "smooth":
        missed = sum(line[2] for line in rec.lines if trace.start < line[1] <= trace.end)
        outcome, reason = _verdict(missed > check["maxMissed"], trace.partial)
        return outcome, reason, missed, check["maxMissed"], trace.start
    # endsAt
    if not trace.moving and trace.node.removed is not None:
        raise _Unknown("removed without moving, so it has no end state")
    last, limit = trace.shown[-1], check.get("tolerance", 0.5)
    rect = check["rect"]
    wrong = any(abs(motion._difference(k, last, {k: v})) > limit + _EPSILON for k, v in rect.items())
    outcome, reason = _complete(trace, not wrong)
    return outcome, reason, {k: round(last[k], 2) for k in rect}, rect, trace.times[-1]


def _aligned(rec, check):
    first, second = (_Trace(rec, selector) for selector in check["nodes"])
    if first.node is second.node:
        raise _Unknown("both selectors name the same node")
    if not (first.moving or second.moving):
        raise _Unknown("no motion")
    tolerance = check.get("tolerance", 0.5)
    result = motion.compare(rec, "#%d" % first.node.nid, rec, "#%d" % second.node.nid, tolerance=tolerance)
    if not result["samplesCompared"]:
        raise _Unknown("no samples where both are presented")
    if result["missing"]:
        raise _Unknown("only one node has samples for part of the time")
    offset = bool(check.get("offset"))
    if offset:
        constant = result["constantOffset"]
        aligned, measured, at = constant["aligned"], constant["maxDelta"], None
    else:
        aligned, at = result["aligned"], result["firstDivergenceMs"]
        measured = {k: v["maxDelta"] for k, v in result["channels"].items()}
    partial = first.partial or second.partial
    if first.moving != second.moving:
        partial = partial or "one node has no motion"
    outcome, reason = _verdict(not aligned, partial)
    return outcome, reason, measured, tolerance, at


def _blocked(rec):
    if rec.reason in ("interrupted", "background", "limit"):
        return "recording ended early: " + rec.reason
    if any(line[4] for line in rec.lines):
        return "recording is truncated"
    if not rec.points:
        return "recording has no samples"
    return None


def evaluate(spec, rec, blocked=None):
    """Outcome of every check in a validated spec against a loaded recording."""
    blocked = blocked or _blocked(rec)
    results = []
    for check in spec["checks"]:
        entry = {key: check[key] for key in ("id", "type", "node", "nodes") if key in check}
        try:
            if blocked:
                raise _Unknown(blocked)
            outcome, reason, measured, limit, at = _judge(rec, check)
        except _Unknown as exc:
            outcome, reason, measured, limit, at = "inconclusive", str(exc), None, None, None
        entry.update(outcome=outcome, measured=measured, limit=limit,
                     atMs=None if at is None else round(at, 2))
        if reason:
            entry["reason"] = reason
        results.append(entry)
    return results


def _overall(outcomes):
    outcomes = set(outcomes)
    if "failed" in outcomes:
        return "failed"
    return "passed" if outcomes == {"passed"} else "inconclusive"


def _report(name, runs):
    outcomes = [check["outcome"] for run in runs for check in run["checks"]]
    outcome = _overall(run["outcome"] for run in runs)
    return {"name": name, "outcome": outcome, "runs": runs,
            "summary": {key: outcomes.count(key) for key in ("passed", "failed", "inconclusive")},
            "exitCode": {"passed": 0, "failed": 1, "inconclusive": 3}[outcome]}


# Session access

def _session(project, action, args):
    from . import sessions
    reply = sessions.call(project, action, args)
    if reply.get("ok") is not True:
        error = reply.get("error") or {}
        raise Fault(error.get("code", "SESSION_ERROR"), error.get("message", "The session operation failed."),
                    reply.get("exitCode") or 4)
    return reply


def _recording(project, session_id, recording_id):
    from .sessions import Store
    from .watch_store import _read
    try:
        directory, _ = Store(project).load(session_id)
        return motion.load(_read(directory, recording_id)[0])
    except SessionError as exc:
        raise Fault(exc.code, str(exc), exc.exit_code) from None
    except motion.MotionError as exc:
        raise Fault("MOTION_RECORDING_INVALID", str(exc), 3) from None


def _result(spec, rec, recording_id, blocked=None):
    checks = evaluate(spec, rec, blocked)
    return {"recordingId": recording_id, "outcome": _overall(c["outcome"] for c in checks), "checks": checks}


def _trigger(project, session_id, trigger):
    request = {"sessionId": session_id, "requestId": uuid.uuid4().hex}
    if "tap" in trigger:
        _session(project, "tap", {**request, "target": trigger["tap"]})
    else:
        _session(project, "runtime", {**request, "operation": "perform", "params": dict(trigger["action"])})


def _record(project, session_id, spec):
    watch = {"sessionId": session_id}
    recording_id = _session(project, "watch", {**watch, "operation": "start",
                                               "targets": list(spec["targets"])})["recordingId"]
    stop = {**watch, "operation": "stop", "recordingId": recording_id}
    stopped = False
    try:
        _trigger(project, session_id, spec["trigger"])
        time.sleep(spec["settleMs"] / 1000)
        _session(project, "watch", stop)
        stopped = True
    finally:
        if not stopped:
            with suppress(Exception):
                _session(project, "watch", stop)
    rec = _recording(project, session_id, recording_id)
    # A recording that ended by itself may not cover the trigger at all.
    blocked = None if rec.reason == "stopped" else "recording ended before it was stopped: " + rec.reason
    return _result(spec, rec, recording_id, blocked)


def handle(name, args, project, home):
    if name == "motion_list" and args == {}:
        return {"specs": [{"name": n, "bundled": False} for n in _names(Path(project).resolve(), _PROJECT_PARTS)]
                + [{"name": n, "bundled": True} for n in _names(_SOURCE, _BUNDLED_PARTS)]}
    if name not in ("motion_run", "motion_check"):
        raise Fault("UNKNOWN_TOOL", "Unknown motion operation.", 2)
    extra = "repeat" if name == "motion_run" else "recordingId"
    if (not _keys(args, ("name", "sessionId"), ("bundled", extra))
            or not _match(args["name"], _NAME) or not _match(args["sessionId"], SESSION_ID.pattern)
            or type(args.get("bundled", False)) is not bool
            or "repeat" in args and not _whole(args["repeat"], 1, 10)
            or "recordingId" in args and not _match(args["recordingId"], SESSION_ID.pattern)):
        raise Fault("INVALID_ARGUMENTS", "Invalid motion spec name, session or option.", 2)
    spec = load_spec(project, args["name"], args.get("bundled", False))
    session_id = args["sessionId"]
    if name == "motion_run":
        runs = []
        for index in range(args.get("repeat", 1)):
            if index:  # Let the previous scene's views go away.
                time.sleep(spec["settleMs"] / 1000)
            runs.append(_record(project, session_id, spec))
        return _report(args["name"], runs)
    # Listing also collects finished recordings from a live app.
    stored = [row["recordingId"] for row in
              _session(project, "watch", {"sessionId": session_id, "operation": "list"})["recordings"]]
    recording_id = args.get("recordingId") or (stored[0] if stored else None)
    if recording_id not in stored:
        raise Fault("WATCH_NOT_FOUND", "No such recording in this session.", 3)
    rec = _recording(project, session_id, recording_id)
    return _report(args["name"], [_result(spec, rec, recording_id)])
