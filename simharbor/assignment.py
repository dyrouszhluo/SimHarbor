"""The host fixes the task and editable file list before giving an agent the workspace."""

import difflib
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from . import review
from .common import atomic, checked_name, mkdir, now, parse_json, write_json
from .devices import path_for, save
from .errors import Failure, require
from .flows import validate_steps
from .workspace import content_digest, inside, prepare, source_directory, source_files, workspace

EXTENSIONS = {".swift", ".m", ".mm", ".h", ".c", ".cpp", ".js", ".jsx", ".ts", ".tsx", ".dart", ".kt"}
ARTIFACT_LIMIT = 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return digest(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())


def validate_task(spec):
    require(
        type(spec) is dict
        and set(spec)
        <= {"version", "name", "goal", "editable", "creatable", "readOnly", "maxAttempts", "scenarios"}
        and type(spec.get("version")) is int
        and spec["version"] == 1,
        "task v1",
    )
    checked_name(spec.get("name"))
    require(isinstance(spec.get("goal"), str) and 0 < len(spec["goal"]) <= 4000, "goal")
    require(type(spec.get("maxAttempts", 5)) is int and 1 <= spec.get("maxAttempts", 5) <= 20, "maxAttempts")
    groups = [spec.get("editable"), spec.get("creatable", []), spec.get("readOnly", [])]
    require(all(type(group) is list for group in groups), "file lists")
    files = [item for group in groups for item in group]
    require(
        len(files) <= 256
        and all(type(path) is str for path in files)
        and len({p.casefold() for p in files}) == len(files),
        "unique allowed files",
    )
    require(type(spec.get("scenarios")) is list and 1 <= len(spec["scenarios"]) <= 12, "scenarios")
    names = set()
    for case in spec["scenarios"]:
        require(type(case) is dict and set(case) == {"name", "steps"}, "scenario")
        name = checked_name(case["name"])
        require(name not in names, "duplicate scenario")
        names.add(name)
        validate_steps(case["steps"], acceptance=True)


def directory(state):
    key = state.get("task")
    if not key:
        raise Failure("NO_TASK", "The host must assign a task first.", 3)
    require(type(key) is str and re.fullmatch("[a-f0-9]{32}", key), "task ID")
    return path_for(state["name"]) / "tasks" / key


def persist(state, task):
    write_json(directory(state) / "task.json", task)


def read_task(state):
    value = parse_json((directory(state) / "task.json").read_bytes())
    if canonical(value["spec"]) != value["digest"] or value["id"] != state["task"]:
        raise Failure("TASK_CHANGED", "The frozen task no longer matches its original digest.", 3)
    return value


def safe_source(root, relative, allow_new=False):
    require(
        type(relative) is str
        and len(relative) <= 512
        and relative.isprintable()
        and relative == Path(relative).as_posix()
        and "\\" not in relative,
        "source path",
    )
    path = inside(root, relative)
    require(
        all(
            not p.startswith(".") and p.lower() not in ("tests", "uitests", "node_modules", "pods")
            for p in Path(relative).parts
        ),
        "source path",
    )
    require(path == root / relative and path.suffix in EXTENSIONS and path.parent.is_dir(), "source location")
    # Case-insensitive volumes can resolve "BUILD" to an excluded "build" directory.
    # Match the exact spelling that source_files uses in the fingerprint and delivery.
    parent = root
    for name in Path(relative).parts[:-1]:
        require(source_directory(name) and name in os.listdir(parent), "project source directory")
        parent /= name
    if not (allow_new and not path.exists()):
        require(
            path.is_file()
            and path.name in os.listdir(parent)
            and path.stat().st_nlink == 1
            and path.stat().st_size <= ARTIFACT_LIMIT,
            "editable source",
        )
    return path


def fixed_inputs(root, editable):
    # Freeze tests, manifests and application files outside the host-selected edit set.
    rows = {}
    for path in source_files(root):
        relative = path.relative_to(root).as_posix()
        if relative not in editable:
            rows[relative] = content_digest(path).hex()
    return canonical(rows)


def assign(state, spec, experiment="default", recall=True, reviews=()):
    validate_task(spec)
    checked_name(experiment)
    cfg = state["config"]
    if cfg.get("mode") != "copy":
        raise Failure("COPY_REQUIRED", "Tasks require --mode copy so the original project stays untouched.", 3)
    root = prepare(state)
    original = {p: safe_source(root, p).read_bytes().decode("utf-8") for p in spec["editable"]}
    require(sum(len(s.encode()) for s in original.values()) <= 16 * ARTIFACT_LIMIT, "task source size")
    for p in spec.get("creatable", []):
        require(not safe_source(root, p, allow_new=True).exists(), "new file already exists")
        original[p] = None
    for p in spec.get("readOnly", []):
        safe_source(root, p)
    require(len(reviews) <= 8 and len(set(reviews)) == len(reviews), "review references")
    notes = [review.summary(review.read(state, key)) for key in reviews]
    require(all(n.get("note") for n in notes), "annotate each review before assignment")
    identity = uuid.uuid4().hex
    project = canonical({k: cfg.get(k) for k in ("source", "bundleId", "kind", "profile", "scheme", "target")})[
        :24
    ]
    task = {
        "id": identity,
        "spec": spec,
        "digest": canonical(spec),
        "started": now(),
        "project": project,
        "phase": "baseline",
        "experiment": experiment,
        "environment": {
            "device": state["device"],
            "runtime": state["runtime"],
            "profile": cfg.get("profile", cfg["kind"]),
        },
        "recall": recall,
        "reviews": notes,
        "fixedInputs": fixed_inputs(root, original),
        "attempts": [],
        "edits": [],
    }
    state["task"] = identity
    mkdir(directory(state))
    write_json(directory(state) / "original.json", original)
    persist(state, task)
    save(state)
    return {"taskId": identity, "name": spec["name"], "digest": task["digest"], "phase": "baseline"}


def source(state, task, relative):
    require(
        any(relative in task["spec"].get(k, []) for k in ("editable", "creatable", "readOnly")),
        "allowed task file",
    )
    path = safe_source(workspace(state), relative)
    data = path.read_bytes()
    try:
        return path, data.decode("utf-8"), digest(data)
    except UnicodeDecodeError:
        raise Failure("NON_TEXT", "The selected file is not UTF-8.") from None


def read(state, task, path, start=1, lines=200, column=0, revision=None):
    _, body, current = source(state, task, path)
    if revision is not None and revision != current:
        raise Failure("STALE_SOURCE", "The file changed between pages. Read it again.", 3)
    content = body.splitlines(keepends=True)
    line = start - 1
    require(not column or (line < len(content) and column < len(content[line])), "column within line")
    excerpt = "".join(content[line : line + lines])[column : column + 48000]
    consumed = column + len(excerpt)
    while line < len(content) and consumed >= len(content[line]):
        consumed -= len(content[line])
        line += 1
    cursor = None
    if line < len(content):
        cursor = {"path": path, "revision": current, "start": line + 1, "column": consumed, "lines": lines}
    return {
        "path": path,
        "revision": current,
        "start": start,
        "column": column,
        "totalLines": len(content),
        "text": excerpt,
        "truncated": cursor is not None,
        "next": cursor,
    }


def allow_edit(task, path):
    require(path in task["spec"]["editable"] or path in task["spec"].get("creatable", []), "editable task file")
    if task["phase"] in ("baseline", "verified", "exhausted", "verifying"):
        raise Failure(
            "EDIT_NOT_READY", "Run the baseline first, or assign a new task if this one is complete.", 3
        )
    require(len(task["edits"]) < 100, "edit budget")


def finish_edit(state, task, path, latest, updated):
    receipt = {"path": path, "before": latest, "revision": digest(updated), "at": now()}
    task["edits"].append(receipt)
    task["phase"] = "edited"
    persist(state, task)
    return receipt


def create(state, task, path, text):
    allow_edit(task, path)
    require(path in task["spec"].get("creatable", []), "new file path")
    file = safe_source(workspace(state), path, allow_new=True)
    updated = text.encode()
    try:
        atomic(file, updated, exclusive=True)
    except FileExistsError:
        raise Failure("STALE_SOURCE", "This file already exists. Read and patch it instead.", 3) from None
    return finish_edit(state, task, path, None, updated)


def patch(state, task, path, revision, before, after=None, delete=False):
    allow_edit(task, path)
    require((after is not None) != delete and before != after, "supply after or delete=true")
    file, content, latest = source(state, task, path)
    if latest != revision:
        raise Failure("STALE_SOURCE", "The file changed. Read it again before editing.", 3)
    if before == "":
        require(content == "" and after, "empty file initialization")
    if content.find(before) < 0 or content.find(before) != content.rfind(before):
        raise Failure("PATCH_AMBIGUOUS", "The exact source fragment must occur once.")
    updated = content.replace(before, after or "", 1).encode("utf-8")
    require(0 < len(updated) <= ARTIFACT_LIMIT, "updated source size")
    atomic(file, updated)
    return finish_edit(state, task, path, latest, updated)


def diff(state, task):
    originals = parse_json((directory(state) / "original.json").read_bytes())
    lines, changed = [], []
    for name, before in originals.items():
        if before is None and not safe_source(workspace(state), name, allow_new=True).exists():
            continue
        _, after, _ = source(state, task, name)
        if before != after:
            changed.append(name)
            for line in difflib.unified_diff(
                (before or "").splitlines(True),
                after.splitlines(True),
                "/dev/null" if before is None else "a/" + name,
                "b/" + name,
            ):
                lines.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return {"files": changed, "patch": "".join(lines)}
