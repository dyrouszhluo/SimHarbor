"""Private, project-local fault records, merged by fingerprint."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from .extension_api import Fault
from .session_protocol import lease, private_directory, read_json

STATES = ("open", "claimed", "resolved")
FAULT_ID = re.compile(r"[0-9a-f]{64}")
# Only identifier-shaped values may appear in compact rows. Reasons and logs never do.
_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_.$]{0,127}")
_FILE = re.compile(r"[A-Za-z0-9_+-][A-Za-z0-9_.+-]{0,119}\.(?:swift|m|mm|c|cc|cpp|cxx|h|hpp|kt|java)")
_SIGNAL = re.compile(r"SIG[A-Z0-9]{1,12}")
_MAX_RECORD = 4 * 1024 * 1024
_MAX_FAULTS = 500
_MAX_SEEN = 256
# D8/R8 and Kotlin number lambdas by position, so unrelated edits rename them.
_SYNTHETIC = ("$r8$lambda$", "$$ExternalSynthetic")
_LAMBDA = re.compile(r"\$lambda\$\d+")


def now_ms():
    return time.time_ns() // 1_000_000


def fingerprint(report):
    """Prefer source identity: raw offsets move in every build and would hide a regression.

    Lines are left out for the same reason. merge() keeps a report that was first
    stored without symbols under its original fault.
    """
    frames = [[os.path.basename(frame["file"]), frame["symbol"]] if frame["file"]
              else frame["symbol"] or [frame["image"], frame["offset"]]
              for frame in _stable(report) if frame["inApp"]][:5]
    return _digest(report, frames)


def _stable(report):
    """Frames with compiler-generated names removed or unnumbered (Android only)."""
    if report["platform"] != "android":
        return report["frames"]
    return [{**frame, "symbol": _LAMBDA.sub("$lambda", frame["symbol"])} if frame["symbol"] else frame
            for frame in report["frames"]
            if not any(mark in (frame["symbol"] or "") for mark in _SYNTHETIC)]


def _digest(report, frames):
    seed = [report["platform"], report["kind"], report["exception"]["type"],
            report["exception"]["signal"], frames]
    return hashlib.sha256(json.dumps(seed, separators=(",", ":")).encode()).hexdigest()


def _files(report):
    """(source-file identity, has no symbols) for an iOS stack, else None.

    The same crash is seen twice on iOS: the host's Apple report has only files and
    lines, DiagKit's has symbols too, repeats the fault frame and keeps thunks.
    """
    rows = [frame for frame in report.get("frames", ()) if frame["inApp"] and frame["file"]]
    if report.get("platform") != "ios" or not rows:
        return None
    names = [os.path.basename(frame["file"]) for frame in rows]
    collapsed = [name for index, name in enumerate(names) if not index or name != names[index - 1]]
    return ([report["kind"], report["exception"]["type"], report["exception"]["signal"]], collapsed[:3],
            not any(frame["symbol"] for frame in rows))


def _known(rows, key, report):
    """The fault this report belongs to: same report, same fingerprint, or the same
    stack of source files when either side has no symbols to tell functions apart."""
    for row in rows:
        if report["id"] in row["reportIds"]:
            return row["faultId"]
    identity = _files(report)
    for row in rows:
        if row["faultId"] == key or key in row.get("aliases", ()):
            return row["faultId"]
    if identity is None:
        return key
    for row in rows:
        other = _files(row["latest"])
        # Prefix, because an optimised build loses callers to inlining.
        size = min(len(identity[1]), len(other[1])) if other else 0
        if other and other[0] == identity[0] and other[1][:size] == identity[1][:size] and (other[2] or identity[2]):
            return row["faultId"]
    return key


def _read(path):
    record = read_json(path, _MAX_RECORD)
    if (record is None or record.get("faultId") != path.stem or record.get("state") not in STATES
            or type(record.get("latest")) is not dict or type(record.get("reportIds")) is not list):
        return None
    return record


def _records(root):
    """Read-only: never creates state. Writers replace files atomically."""
    directory = Path(root) / "faults"
    try:
        private_directory(directory)
    except FileNotFoundError:
        return []
    rows = []
    for path in directory.glob("*.json"):
        if FAULT_ID.fullmatch(path.stem):
            try:
                record = _read(path)
            except FileNotFoundError:
                continue
            if record:
                rows.append(record)
    rows.sort(key=lambda row: (row["lastSeen"], row["faultId"]), reverse=True)
    return rows


def _write(path, record):
    data = json.dumps(record, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > _MAX_RECORD:
        record["latest"]["logs"] = []
        data = json.dumps(record, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()
    fd, pending = tempfile.mkstemp(prefix=".pending-", dir=path.parent)  # mode 0600
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, path)
    finally:
        if os.path.lexists(pending):
            os.unlink(pending)


def _directory(root):
    return private_directory(Path(root) / "faults", create=True)


def merge(root, key, report, symbolication):
    """Add one validated report under its fingerprint; repeated report IDs are no-ops."""
    directory = _directory(root)
    path = directory / (key + ".json")
    latest = {**report, "symbolication": symbolication}
    stamp = report["capturedAt"]
    with lease(directory / ".lock"):
        known = _known(_records(root), key, report)
        path = directory / (known + ".json")
        record = _read(path) if os.path.lexists(path) else None
        if record is None:
            if not os.path.lexists(path) and sum(1 for _ in directory.glob("*.json")) >= _MAX_FAULTS:
                return "capacity"
            record = {"version": 1, "faultId": known, "platform": report["platform"], "faultKind": report["kind"],
                      "state": "open", "count": 1, "firstSeen": stamp, "lastSeen": stamp, "regressions": 0,
                      "reportIds": [report["id"]], "latest": latest}
            _write(path, record)
            return "new"
        if report["id"] in record["reportIds"]:
            old = record["latest"]
            if old["id"] == report["id"] and symbolication == "matched" and old.get("symbolication") != "matched":
                record["latest"] = latest
                _write(path, record)
            return "seen"
        outcome = "merged"
        if record["state"] == "resolved":
            outcome = "reopened"
            record["state"] = "open"
            record["regressions"] += 1
            record.pop("claim", None)
        if key != record["faultId"] and key not in record.get("aliases", ()):
            record["aliases"] = (record.get("aliases", []) + [key])[-16:]
        record["count"] += 1
        record["reportIds"] = (record["reportIds"] + [report["id"]])[-_MAX_SEEN:]
        record["firstSeen"] = min(record["firstSeen"], stamp)
        record["lastSeen"] = max(record["lastSeen"], stamp)
        if stamp >= record["latest"]["capturedAt"]:
            record["latest"] = latest
        _write(path, record)
        return outcome


def summary(record):
    """Compact row without free text."""
    latest = record["latest"]
    row = {"kind": "fault", "faultId": record["faultId"], "platform": record["platform"],
           "faultKind": record["faultKind"], "count": record["count"], "lastSeen": record["lastSeen"],
           "nextAction": {"kind": "inspect_fault", "actor": "agent"}}
    exception = latest.get("exception", {})
    for name, pattern, value in (("signal", _SIGNAL, exception.get("signal")),
                                 ("type", _TYPE, exception.get("type"))):
        if type(value) is str and pattern.fullmatch(value):
            row[name] = value
    for frame in latest.get("frames", []):
        name = os.path.basename(frame.get("file") or "")
        if frame.get("inApp") and _FILE.fullmatch(name):
            row["file"] = name
            if type(frame.get("line")) is int:
                row["line"] = frame["line"]
            break
    return row


def open_faults(root, *, limit=50):
    """Unresolved (open or claimed) faults for a project's private state directory."""
    return [summary(row) for row in _records(root) if row["state"] != "resolved"][:limit]


def reported(root):
    """Every report ID already represented by a fault, whatever its state."""
    return {item for row in _records(root) for item in row["reportIds"]}


def listing(root, state=None, limit=20):
    rows = [row for row in _records(root) if state is None or row["state"] == state]
    return {"faults": [{**summary(row), "state": row["state"]} for row in rows[:limit]],
            "hasMore": len(rows) > limit}


def _missing():
    return Fault("FAULT_NOT_FOUND", "The fault does not exist in this project.", 3)


def _path(root, fault_id):
    if type(fault_id) is not str or not FAULT_ID.fullmatch(fault_id):
        raise _missing()
    return Path(root) / "faults" / (fault_id + ".json")


def show(root, fault_id):
    path = _path(root, fault_id)
    try:
        private_directory(path.parent)
        record = _read(path)
    except FileNotFoundError:
        record = None
    if not record:
        raise _missing()
    return {key: value for key, value in record.items() if key not in ("reportIds", "aliases")}


def change(root, fault_id, apply):
    path = _path(root, fault_id)
    directory = _directory(root)
    with lease(directory / ".lock"):
        record = _read(path) if os.path.lexists(path) else None
        if not record:
            raise _missing()
        apply(record)
        _write(path, record)
    return record
