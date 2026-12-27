"""Window-space observations from opt-in Android and ArkUI probes.

The pinned TouchRig file reader is specific to Core Animation and points. Feed
its geometry analysis directly, retaining missing samples and unknown goals.
"""

import bisect
import math
import os
import re

from vendor.touchrig.apploop import motion, motion_checks, watch_store
from vendor.touchrig.apploop.session_protocol import SESSION_ID, open_private, private_directory

from . import rig, watch_format
from .common import atomic, encode, parse_json
from .contract import OPS, schema, string, validate
from .errors import Failure, require

LIMIT = 2 * 1024 * 1024
PLATFORMS = {"android": ("dp", "OnPreDraw"), "harmony": ("vp", "UIContext.postFrameCallback")}
LEGACY_HARMONY = ("vp", "Animator.onFrame")
AFTER_TRAVERSAL = ("dp", "UIThread.afterTraversal")
TARGET = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")
READS = (*watch_store.READS, "motion")
DESCRIPTIONS = {
    "start": "Record up to eight registered targets in a Debug app. Trigger the animation after start.",
    "stop": "Finish and retain the recording with a motion report. Call after the animation has settled.",
    "status": "Read the last known recording state without starting or stopping an animation.",
    "list": "List retained local recordings, newest first.",
    "frames": "Page through one target's sampled geometry. A null model means its goal was unknown.",
    "tree": "Read the watched nodes at a given time in milliseconds.",
    "compare": "Compare two targets, optionally from different recordings on the same platform.",
    "report": "Summarize motion segments, wrong-way movement, jumps and overshoot.",
    "motion": "Evaluate motion checks. Only outcome=passed is a pass. Display smoothness is not sampled.",
}


def inputs(op):
    if op == "animate":
        return schema(
            {
                "scene": string(
                    "sheet",
                    "sheet-wrong-way",
                    "pair",
                    "pair-drift",
                    "system-scroll",
                    "fitted-scroll",
                    "linear-scroll",
                    "paired-scroll",
                ),
                "recordingId": watch_store.FIELDS["recordingId"],
            },
            ["scene"],
        )
    if op == "motion":
        return OPS["touchrig.motion"].inputs
    fields = {key: watch_store.FIELDS[key] for key in sorted(watch_store._ALLOWED[op])}
    if op == "start":
        fields["region"] = watch_format.REGION
        fields["targets"] = {
            **fields["targets"],
            "description": "Unique registered probe names or resource IDs. Empty selects the app defaults.",
            "items": {"type": "string", "pattern": TARGET.pattern, "maxLength": 64},
        }
    return schema(fields, [watch_store._REQUIRED[op]] if op in watch_store._REQUIRED else [])


def arguments(op, params):
    options = dict(params)
    validate(options, inputs(op))
    if op == "motion":
        rig.validate("touchrig.motion", options)
    elif op != "animate":
        region = watch_format.pop_region(options, op)
        options["operation"] = op
        watch_store.validate_query(options)
        options.pop("operation")
        options.update(region)
        if op == "start":
            require(len(set(options["targets"])) == len(options["targets"]), "unique watch targets")
    return options


def _check(ok):
    if not ok:
        raise Failure("MOTION_RECORDING_INVALID", "Malformed, incomplete or mismatched watch recording.", 3)


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high and math.isfinite(value)


def _geometry(raw):
    _check(type(raw) is list and len(raw) == 6 and all(_number(v, -1e7, 1e7) for v in raw))
    _check(raw[2] >= 0 and raw[3] >= 0 and 0 <= raw[4] <= 1)
    return dict(zip(motion.CHANNELS, raw))


def decode(data, identity, platform):
    """Validate bounded native data before invoking any shared TouchRig analysis."""
    _check(len(data) <= LIMIT and SESSION_ID.fullmatch(identity) and platform in PLATFORMS)
    raw = parse_json(data)
    _check(type(raw) is dict)
    uptime = None
    if platform == "android" and "startUptimeMs" in raw:
        uptime = raw.pop("startUptimeMs")
        _check(_number(uptime, 0, 1e13))
    epoch = None
    if platform == "harmony" and "startEpochMs" in raw:
        epoch = raw.pop("startEpochMs")
        _check(_number(epoch, 1, 1e13))
    version = raw.get("version")
    _check(type(version) is int and version in (1, 2))
    after_traversal = "phase" in raw
    if after_traversal:
        _check(platform == "android" and version == 2 and raw.pop("phase") == "afterTraversal")
    region = raw.pop("region", watch_format.WINDOW) if version == 2 else None
    _check(version == 1 or watch_format.valid_region(region))
    _check(set(raw) == {"version", "recordingId", "reason", "targets", "frames"})
    _check(raw["recordingId"] == identity)
    _check(raw["reason"] in ("stopped", "duration", "limit", "background"))
    targets, frames = raw["targets"], raw["frames"]
    _check(type(targets) is list and 1 <= len(targets) <= 8)
    _check(all(type(k) is str and TARGET.fullmatch(k) for k in targets) and len(set(targets)) == len(targets))
    _check(type(frames) is list and 1 <= len(frames) <= motion.MAX_SAMPLES)
    unit, source = LEGACY_HARMONY if platform == "harmony" and version == 1 else PLATFORMS[platform]
    if after_traversal:
        unit, source = AFTER_TRAVERSAL
    rec = motion.Recording({"recordingId": identity, "targets": targets, "unit": unit, "source": source})
    rec.start_uptime_ms = uptime
    rec.start_epoch_ms = epoch
    rec.header.update(version=version, region=region)
    names = set(targets)
    stream = watch_format.expand(frames, names) if version == 2 else frames
    previous, changed = None, 0
    angles = {}
    for i, frame in enumerate(stream):
        _check(type(frame) is dict and {"t", "nodes"} <= frame.keys() <= {"t", "nodes", "goals", "missed"})
        t, missed = frame["t"], frame.get("missed", 0)
        _check(_number(t, rec.times[-1] if i else 0, 60000) and type(missed) is int and 0 <= missed <= 10000)
        shown, goals = frame["nodes"], frame.get("goals", {})
        _check(type(shown) is dict and type(goals) is dict and goals.keys() <= shown.keys() <= names)
        changed += previous != (shown, goals) and (version == 1 or i > 0 or bool(shown))
        previous = shown, goals
        rec.times.append(t)
        rec.points.append((i, t, i, False, missed))
        rec.lines.append((i, t, missed, None, False))
        for index, target in enumerate(targets):
            nid = index + 1
            if target in shown and nid not in rec.nodes:
                rec.nodes[nid] = motion._Node(nid, None, source, target, index, False, 1, i)
                # No local layer hierarchy. The report inspects the initial native state for inheritance.
                rec.nodes[nid].states.append((None, None))
                rec._series[nid] = []
            if nid not in rec.nodes:
                continue
            model = _geometry(goals[target]) if target in goals else None
            value = _geometry(shown[target]) if target in shown else None
            for layer, geometry in enumerate((model, value)):
                if geometry is not None:
                    angle = geometry["rotation"]
                    angle += 360 * round((angles.get((nid, layer), angle) - angle) / 360)
                    angles[nid, layer] = geometry["rotation"] = angle
                else:
                    angles.pop((nid, layer), None)
            rec._series[nid].append((i, model, value))
    rec.footer = {"samples": len(frames), "t": rec.times[-1], "reason": raw["reason"], "changedFrames": changed}
    return rec


def _summary(rec):
    return {
        "recordingId": rec.recording_id,
        "source": rec.header["source"],
        "targets": rec.targets,
        "durationMs": round(rec.end_ms, 2),
        "reason": rec.reason,
        "samples": rec.samples,
        "changedFrames": rec.footer["changedFrames"],
    }


def _tree(rec, at):
    i = max(0, bisect.bisect_right(rec.times, at) - 1)
    rows = []
    for nid, node in rec.nodes.items():
        if i >= node.added:
            _, model, shown = rec._series[nid][i - node.added]
            if shown is not None:
                rows.append(
                    {
                        "ref": f"#{nid}",
                        "id": node.identifier,
                        "parent": None,
                        "class": node.cls,
                        "target": node.identifier,
                        "model": motion._rect(model),
                        "presentation": motion._rect(shown),
                    }
                )
    return {"i": i, "tMs": rec.times[i], "nodes": rows, "truncated": False}


def _has_gap(rec, node):
    series = rec._series[node.nid]
    start, end = motion._motion(rec, series)
    if start is None:
        return False
    for (a, _, before), (b, _, after) in zip(series, series[1:]):
        if rec.times[a] < start or rec.times[b] > end:
            continue
        gap = rec.times[b] - rec.times[a]
        if rec.lines[b][2] or gap > 100 or (gap == 0 and before != after):
            return True
    return False


def _evaluate(rec, checks):
    output = motion_checks._result({"checks": checks}, rec, rec.recording_id)
    for spec, check in zip(checks, output["checks"]):
        reason = None
        if spec["type"] == "smooth":
            reason = "No display presentation timing in this recording"
        elif check["outcome"] == "passed":
            for name in spec.get("nodes", [spec.get("node")]):
                node = motion._resolve(rec, name)
                if node.added or any(row[2] is None for row in rec._series[node.nid]):
                    reason = "Missing target samples"
                elif spec["type"] != "endsAt" and _has_gap(rec, node):
                    reason = "Sampling gap"
        if reason:
            check.update(outcome="inconclusive", measured=None, atMs=None, reason=reason)
    output["outcome"] = motion_checks._overall(r["outcome"] for r in output["checks"])
    return output


class Recordings:
    def __init__(self, folder, platform):
        self.folder = private_directory(folder, create=True)
        self.platform = platform
        unit, source = PLATFORMS[platform]
        self.meta = {"platform": platform, "unit": unit, "source": source, "displayTiming": False}

    def ids(self):
        paths = [p for p in self.folder.glob("*.json") if SESSION_ID.fullmatch(p.stem)]
        return [p.stem for p in sorted(paths, key=lambda p: p.lstat().st_mtime_ns, reverse=True)]

    def load(self, identity):
        require(type(identity) is str and SESSION_ID.fullmatch(identity), "recordingId")
        try:
            with os.fdopen(open_private(self.folder / (identity + ".json")), "rb") as stream:
                return decode(stream.read(LIMIT + 1), identity, self.platform)
        except FileNotFoundError:
            raise Failure("WATCH_NOT_FOUND", "No such recording for this app.", 3) from None

    def save(self, data, identity, targets, region=None):
        rec = decode(data, identity, self.platform)
        _check(not targets or rec.targets == targets)
        _check(region is None or rec.header["region"] == region)
        atomic(self.folder / (identity + ".json"), data, exclusive=True)
        for old in self.ids()[watch_store.KEEP :]:
            (self.folder / (old + ".json")).unlink(missing_ok=True)
        return rec

    def query(self, op, params):
        if op == "list":
            return {
                **self.meta,
                "recordings": [_summary(self.load(key)) for key in self.ids()[: watch_store.KEEP]],
            }
        identity = params.get("recordingId") or next(iter(self.ids()), None)
        if not identity:
            raise Failure("WATCH_NOT_FOUND", "No retained watch recording for this app.", 3)
        rec = self.load(identity)
        try:
            if op == "report":
                result = motion.report(rec)
                for entry in result["nodes"]:
                    entry.pop("inherited", None)
            elif op == "frames":
                result = motion.frames(
                    rec, params["node"], after=params.get("after", -1), limit=params.get("limit", 60)
                )
            elif op == "tree":
                result = _tree(rec, params["atMs"])
            elif op == "compare":
                other = self.load(params["otherRecordingId"]) if "otherRecordingId" in params else rec
                a, b = params["nodes"]
                result = motion.compare(rec, a, other, b, tolerance=params.get("tolerance", 0.5))
                result["otherRecordingId"] = other.recording_id
            elif op == "motion":
                result = _evaluate(rec, params["checks"])
            else:
                raise Failure("INVALID_ARGUMENT", "Unknown watch query.")
        except motion.MotionError as error:
            raise Failure("WATCH_QUERY_INVALID", str(error)) from None
        result.update(self.meta, recordingId=identity, source=rec.header["source"])
        if rec.header["version"] == 2:
            result.update(recordingVersion=2, keyframeInterval=watch_format.INTERVAL, region=rec.header["region"])
        require(len(encode(result).encode()) <= 300 * 1024, "watch result size")
        return result
