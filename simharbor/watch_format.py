"""Refresh-indexed Animation Watch snapshots shared by the three native readers."""

import math

from .errors import Failure, require

INTERVAL = 30
WINDOW = [0, 0, 1, 1]
REGION = {
    "type": "array",
    "minItems": 4,
    "maxItems": 4,
    "items": {"type": "number", "minimum": 0, "maximum": 1},
    "description": "Start only. Visible window fraction [left, top, width, height]. Default is the whole window.",
}


def valid_region(value):
    return (
        type(value) is list
        and len(value) == 4
        and all(type(x) in (int, float) and 0 <= x <= 1 and math.isfinite(x) for x in value)
        and value[2] > 0
        and value[3] > 0
        and value[0] + value[2] <= 1
        and value[1] + value[3] <= 1
    )


def pop_region(options, operation):
    if "region" not in options:
        return {}
    region = options.pop("region")
    require(operation == "start" and valid_region(region), "start region [left,top,width,height] in the window")
    return {"region": region}


def full(index):
    # Human-readable refresh numbers are one-based. The wire index starts at zero.
    return index == 0 or (index + 1) % INTERVAL == 0


def checkpoint(index):
    return max(0, (index + 1) // INTERVAL * INTERVAL - 1)


def numbered(row, index):
    return (
        type(row) is dict
        and type(row.get("i")) is int
        and row["i"] == index
        and (row.get("full") is True if full(index) else "full" not in row)
    )


def _check(ok):
    if not ok:
        raise Failure("MOTION_RECORDING_INVALID", "Invalid animation checkpoint or delta.", 3)


def expand(frames, names, *, start=0):
    """Reconstruct Android/ArkUI states. A rotated seek starts at a standalone checkpoint."""
    _check(type(frames) is list and type(start) is int and 0 <= start < len(frames) and full(start))
    shown, goals = {}, {}
    previous = 0
    for i in range(start, len(frames)):
        row = frames[i]
        _check(numbered(row, i))
        _check({"t"} <= row.keys() <= {"i", "t", "full", "nodes", "goals", "remove", "missed"})
        t, missed = row["t"], row.get("missed", 0)
        _check(
            type(t) in (int, float) and previous <= t <= 60000 and type(missed) is int and 0 <= missed <= 10000
        )
        previous = t
        changes, targets, removed = row.get("nodes", {}), row.get("goals", {}), row.get("remove", [])
        _check(type(changes) is dict and type(targets) is dict and targets.keys() <= changes.keys() <= names)
        _check(type(removed) is list and all(type(k) is str and k in names for k in removed))
        gone = set(removed)
        _check(len(removed) == len(gone) and not gone.intersection(changes))
        if full(i):
            _check("nodes" in row)
            if i != start or start == 0:
                _check(gone == shown.keys() - changes.keys())
            shown, goals = {}, {}
        else:
            _check(gone <= shown.keys())
            for key in gone:
                del shown[key]
                goals.pop(key, None)
        for key, value in changes.items():
            shown[key] = value
            if key in targets:
                goals[key] = targets[key]
            else:
                goals.pop(key, None)
        yield {"t": t, "nodes": shown.copy(), "goals": goals.copy(), "missed": missed}
