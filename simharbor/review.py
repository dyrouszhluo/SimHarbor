"""Freeze simulator evidence before accepting a user's annotation. Notes do not change test verdicts."""

import contextlib
import re
import uuid

from . import devices, interactions, runtime, worker
from .common import mkdir, now, parse_json, write_json
from .errors import Failure, require
from .touchrig.reports import redact


def folder(state, key):
    require(type(key) is str and re.fullmatch(r"[0-9a-f]{32}", key), "review ID")
    root = devices.path_for(state["name"]) / "reviews" / key
    require(root.resolve() == root, "review path")
    return root


def read(state, key):
    path = folder(state, key) / "snapshot.json"
    if not path.is_file() or path.is_symlink():
        raise Failure("REVIEW_MISSING", "This review is unavailable on the connected instance.", 3)
    record = parse_json(path.read_bytes())
    require(record["id"] == key and record["instance"] == state["id"], "review identity")
    return record


def summary(record):
    return {
        key: record[key] for key in ("id", "created", "bundleId", "buildId", "note", "image") if key in record
    }


def freeze(state):
    meta = runtime.installed(state)
    runtime.target(state)
    worker.require_running(worker.debug(state))
    key = uuid.uuid4().hex
    base = mkdir(folder(state, key))
    snapshot = interactions.tree(state)
    interactions.screenshot(state, base / "screen.png")
    record = {
        "id": key,
        "instance": state["id"],
        "created": now(),
        "bundleId": meta["bundleId"],
        "buildId": meta["buildId"],
        "image": "/v1/review/" + key,
        "ui": redact(snapshot),
    }
    if "runtime" in state["config"].get("touchrig", []):
        with contextlib.suppress(Failure):
            view = runtime.sdk(state, "runtime", timeout=1.5)
            record["runtime"] = {k: view[k] for k in ("route", "storage", "network")}
    write_json(base / "snapshot.json", record)
    return summary(record)


def anchor(snapshot, x, y):
    left, top, width, height = snapshot["screen"]
    px, py = left + width * x, top + height * y
    candidates = []
    for item in snapshot["nodes"]:
        ox, oy, w, h = item["frame"]
        if not (ox <= px <= ox + w and oy <= py <= oy + h) or item["role"] in ("Application", "Window"):
            continue
        if item["id"] or item["label"]:
            candidates.append((not bool(item["id"]), w * h, item))
    if not candidates:
        return None
    best = min(candidates, key=lambda c: c[:2])[2]
    return {k: best[k] for k in ("id", "role", "label", "frame")}


def annotate(state, id, text, x, y):
    record = read(state, id)
    if "note" in record:
        raise Failure("ALREADY_ANNOTATED", "This frame already has a note. Freeze another observation.", 3)
    require(text.strip(), "non-empty note")
    record["note"] = {
        "text": redact(text.strip()),
        "x": x,
        "y": y,
        "element": anchor(record["ui"], x, y),
        "created": now(),
    }
    write_json(folder(state, id) / "snapshot.json", record)
    return summary(record)


def recent(state, limit=12):
    root = devices.path_for(state["name"]) / "reviews"
    if not root.is_dir():
        return {"reviews": []}
    result = []
    for path in sorted(root.iterdir(), key=lambda item: item.stat().st_mtime_ns, reverse=True):
        if not path.is_dir() or path.is_symlink():
            continue
        with contextlib.suppress(Failure, FileNotFoundError):
            record = read(state, path.name)
            if "note" in record:
                result.append(summary(record))
        if len(result) >= limit:
            break
    return {"reviews": result}


def invoke(state, name, args):
    if name == "review.freeze":
        return freeze(state)
    if name == "review.annotate":
        return annotate(state, **args)
    if name == "review.show":
        return read(state, args["id"])
    if name == "review.list":
        return recent(state, **args)
    raise Failure("INVALID_ARGUMENT", "Unknown review operation.")
