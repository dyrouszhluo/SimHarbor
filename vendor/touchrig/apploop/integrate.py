"""Add TouchRig's kits to an existing app, and remove them again.

`plan` is read-only and returns a digest. `apply` recomputes the plan and writes it only when the digest
still matches, atomically. A receipt in the project lets `remove` restore the original bytes.
The receipt is project data: every path in it is checked again before use.
"""

import base64
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from . import integrate_android, integrate_ios
from . import integrate_common as common
from .extension_api import Fault, tool

RECEIPT = ".touchrig/integrate.json"
_MAX_DIFF = 120_000
_GENERATED = ("build", ".build", ".swiftpm", ".gradle", ".kotlin")

_COMMON = {
    "kit": {"type": "string", "enum": ["diag", "runtime", "all"],
            "description": "diag (crash and logs, all builds), runtime (Debug only) or all (default)."},
    "platform": {"type": "string", "enum": ["ios", "android"], "description": "Needed if both are present."},
    "target": {"type": "string", "minLength": 1, "maxLength": 300, "description": "iOS app target."},
    "module": {"type": "string", "minLength": 1, "maxLength": 300, "description": "Android app module."},
}
_DIGEST = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
TOOLS = [
    tool("integrate_plan", "Preview adding TouchRig kits to this existing app: files, unified diff, manual "
         "steps and a plan digest. Read-only.", _COMMON),
    tool("integrate_apply", "Apply exactly the plan with this digest, or change nothing. Use the same kit, "
         "platform, target and module as for the plan.",
         {**_COMMON, "digest": {**_DIGEST, "description": "planDigest from integrate plan."},
          "allowDirty": {"type": "boolean", "description": "Edit files that have uncommitted changes."}},
         ["digest"]),
    tool("integrate_status", "Show what TouchRig integrate changed here and what was modified since."),
    tool("integrate_remove", "Remove the integration recorded in this project. Untouched files are restored "
         "byte for byte; modified ones only lose marked blocks, and kept files are reported.",
         {"digest": {**_DIGEST, "description": "planDigest from integrate status."}}, ["digest"]),
]


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def build_plan(root, args):
    kit = args.get("kit", "all")
    kits = ["diag", "runtime"] if kit == "all" else [kit]
    platform = args.get("platform")
    if not platform:
        found = [name for name, present in (("ios", integrate_ios.projects(root)),
                                            ("android", integrate_android.roots(root))) if present]
        if len(found) > 1:
            raise Fault("AMBIGUOUS_TARGET", "Both iOS and Android projects are present; pass --platform.", 2)
        if not found:
            raise Fault("UNSUPPORTED_PROJECT", "No .xcodeproj or Gradle settings file was found. A plain Swift "
                        "package has no app target; add the kits by hand (docs/integrate.md).", 3)
        platform = found[0]
    if platform == "ios":
        result = integrate_ios.plan(root, kits, args.get("target"))
    else:
        result = integrate_android.plan(root, kits, args.get("module"))
    for path in result.creates:
        if common.safe_path(root, path).exists():
            raise Fault("KITS_EXIST", f"Refusing to overwrite an existing file: {path}", 3)
    for path in result.edits:
        common.safe_path(root, path)
    return result


def digest_of(result):
    value = [result.platform, result.target, result.kits, result.manual,
             sorted((p, _sha(a), _sha(b)) for p, (a, b) in result.edits.items()),
             sorted((p, _sha(b)) for p, b in result.creates.items())]
    return _sha(json.dumps(value).encode())


def _diff(path, before, after):
    lines = difflib.unified_diff(before.decode().splitlines(keepends=True), after.decode().splitlines(keepends=True),
                                 "a/" + path, "b/" + path)
    return "".join(line if line.endswith("\n") else line + "\n" for line in lines)


def _describe(result):
    vendored = sorted(p for p in result.creates if common.KITS_DIR in Path(p).parts)
    other = sorted(set(result.creates) - set(vendored))
    text = "".join(_diff(p, a, b) for p, (a, b) in sorted(result.edits.items()))
    text += "".join(_diff(p, b"", result.creates[p]) for p in other)
    return {"platform": result.platform, "target": result.target, "kits": result.kits,
            "applicationId": result.meta.get("applicationId"),
            "planDigest": digest_of(result), "edited": sorted(result.edits), "created": other,
            "vendored": vendored, "diff": text[:_MAX_DIFF], "diffTruncated": len(text) > _MAX_DIFF,
            "manualSteps": result.manual, "notes": result.notes}


def _dirty(root, paths):
    try:
        done = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "-z", "--", *paths],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if done.returncode:
        return []
    return [entry[3:].decode(errors="replace") for entry in done.stdout.split(b"\0") if len(entry) > 3]


def _write(path, data):
    """Replace one file atomically, keeping its mode."""
    temporary = path.with_name(path.name + ".touchrig-tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(descriptor, "wb") as out:
            out.write(data)
        if path.exists():
            shutil.copymode(path, temporary)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _missing_dirs(root, paths):
    found = set()
    for path in paths:
        for parent in Path(path).parents:
            if parent.parts and not (root / parent).exists():
                found.add(parent.as_posix())
    return sorted(found)


def _prune(root, directories):
    """Remove directories the integration created, if only empty directories remain in them."""
    for directory in list(directories):
        top = root / directory
        if top.is_dir() and not top.is_symlink():
            directories = list(directories) + [
                (Path(parent) / name).relative_to(root).as_posix()
                for parent, names, _ in os.walk(top) for name in names]
    for directory in sorted(directories, key=lambda d: -len(Path(d).parts)):
        try:
            common.safe_path(root, directory).rmdir()
        except (OSError, Fault):
            pass


def _snapshot(root, paths):
    result = {}
    for path in paths:
        target = common.safe_path(root, path)
        result[path] = target.read_bytes() if target.is_file() else None
    return result


def apply(root, args):
    if common.safe_path(root, RECEIPT).exists():
        raise Fault("ALREADY_INTEGRATED", "A receipt exists. Run integrate remove first.", 3)
    result = build_plan(root, args)
    if digest_of(result) != args["digest"]:
        raise Fault("PLAN_CHANGED", "Files or options differ from the plan. Run integrate plan again.", 3)
    if not args.get("allowDirty"):
        dirty = _dirty(root, sorted(result.edits)) if result.edits else []
        if dirty:
            raise Fault("UNCOMMITTED_CHANGES", "Commit these first or pass --allow-dirty: "
                        + ", ".join(dirty)[:600], 3)
    resolved = integrate_ios.resolved_files(root) if result.platform == "ios" else []
    previous = _snapshot(root, resolved)
    writes = {**{p: b for p, (_, b) in result.edits.items()}, **result.creates}
    directories = _missing_dirs(root, list(writes) + [RECEIPT] + resolved)
    originals = _snapshot(root, list(writes) + [RECEIPT])
    receipt = {
        "version": 1, "planDigest": args["digest"], "platform": result.platform, "target": result.target,
        "kits": result.kits, "meta": result.meta, "directories": directories,
        "edited": {p: {"before": base64.b64encode(a).decode(), "afterSha": _sha(b)}
                   for p, (a, b) in result.edits.items()},
        "created": {p: _sha(b) for p, b in result.creates.items()},
        "resolved": {p: None if d is None else base64.b64encode(d).decode() for p, d in previous.items()},
    }
    try:
        for path, data in writes.items():
            target = common.safe_path(root, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            _write(target, data)
        if result.platform == "ios":
            integrate_ios.validate(root, result)
        common.safe_path(root, RECEIPT).parent.mkdir(exist_ok=True)
        _write(root / RECEIPT, (json.dumps(receipt, indent=1) + "\n").encode())
    except BaseException:
        for path, data in {**originals, **previous}.items():
            target = root / path
            if data is not None:
                _write(target, data)
            elif target.is_file():
                target.unlink()
        _prune(root, directories)
        raise
    described = _describe(result)
    described.pop("diff")
    return {**described, "applied": True, "receipt": RECEIPT}


def _receipt(root):
    path = common.safe_path(root, RECEIPT)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_bytes())
        if (data["version"] != 1 or not all(type(data[k]) is dict for k in ("edited", "created", "resolved", "meta"))):
            raise ValueError
        for key in ("edited", "created", "resolved"):
            for name in data[key]:
                common.safe_path(root, name)
        for name in data["created"]:
            # Removal may delete only vendored files, a new Application class or a new gradle.properties.
            parts = Path(name).parts
            if not (common.KITS_DIR in parts or parts[-1] in ("TouchRigApplication.kt", "gradle.properties")):
                raise ValueError
        for name in data["resolved"]:
            if Path(name).name != "Package.resolved":
                raise ValueError
    except (ValueError, KeyError, TypeError):
        raise Fault("RECEIPT_INVALID", "The integration receipt is damaged or unsafe.", 3)
    return data


def _state(root, path, expected):
    target = common.safe_path(root, path)
    if not target.is_file():
        return "missing"
    return "unchanged" if _sha(target.read_bytes()) == expected else "modified"


def status(root):
    receipt = _receipt(root)
    if not receipt:
        return {"integrated": False}
    files = {p: _state(root, p, e["afterSha"]) for p, e in receipt["edited"].items()}
    files.update({p: _state(root, p, s) for p, s in receipt["created"].items()})
    return {"integrated": True, "platform": receipt["platform"], "target": receipt["target"],
            "kits": receipt["kits"], "planDigest": receipt["planDigest"],
            "changedSince": {p: s for p, s in sorted(files.items()) if s != "unchanged"},
            "files": len(files)}


def _reverse(path, text, meta):
    """Undo only TouchRig's additions in a file the user changed. None means leave it alone."""
    if path == meta.get("pbxproj"):
        return integrate_ios.strip_project(text, meta)
    manifest = meta.get("manifest") or {}
    if path == manifest.get("path"):
        attribute = f' android:name="{manifest["value"]}"'
        return text.replace(attribute, "", 1) if attribute in text else None
    stripped, count = common.strip_blocks(text)
    return stripped if count else None


def _resolved_without_ours(current, previous):
    """Package.resolved content to leave behind: (action, bytes)."""
    try:
        pins = json.loads(current)["pins"]
        before = json.loads(previous)["pins"] if previous is not None else []
    except (ValueError, KeyError, TypeError):
        return "keep", None
    known = {p.get("identity") for p in before}
    if {p.get("identity") for p in pins} - known - {"kscrash"}:
        return "keep", None
    if previous is None:
        return "delete", None
    return ("write", previous) if [p for p in pins if p.get("identity") in known] == before else ("keep", None)


def remove(root, args):
    receipt = _receipt(root)
    if not receipt:
        raise Fault("NOT_INTEGRATED", "There is no integration receipt in this project.", 2)
    if receipt["planDigest"] != args["digest"]:
        raise Fault("PLAN_CHANGED", "The digest does not match the receipt; run integrate status.", 3)
    writes, deletes, report = {}, [], {"restored": [], "reversed": [], "removed": [], "kept": []}
    for path, entry in receipt["edited"].items():
        state = _state(root, path, entry["afterSha"])
        if state == "unchanged":
            writes[path] = base64.b64decode(entry["before"])
            report["restored"].append(path)
            continue
        changed = None
        if state == "modified":
            try:
                changed = _reverse(path, common.read_text(root, path), receipt["meta"])
            except Fault:
                changed = None
        if changed is None:
            report["kept"].append({"path": path, "reason": f"{state}; TouchRig's additions were not found"})
        else:
            writes[path] = changed.encode()
            report["reversed"].append(path)
    for path, expected in receipt["created"].items():
        state = _state(root, path, expected)
        if state == "unchanged":
            deletes.append(path)
            report["removed"].append(path)
        elif state == "modified":
            report["kept"].append({"path": path, "reason": "modified since it was added"})
    for path, encoded in receipt["resolved"].items():
        target = common.safe_path(root, path)
        if not target.is_file():
            continue
        previous = None if encoded is None else base64.b64decode(encoded)
        if target.read_bytes() == previous:
            continue
        action, data = _resolved_without_ours(target.read_bytes(), previous)
        if action == "write":
            writes[path] = data
        elif action == "delete":
            deletes.append(path)
        else:
            report["kept"].append({"path": path, "reason": "has package pins TouchRig did not add"})

    originals = _snapshot(root, list(writes) + deletes + [RECEIPT])
    try:
        for path, data in writes.items():
            _write(common.safe_path(root, path), data)
        for path in deletes:
            common.safe_path(root, path).unlink()
        (root / RECEIPT).unlink()
    except BaseException:
        for path, data in originals.items():
            if data is not None:
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                _write(root / path, data)
        raise
    directories = list(receipt["directories"])
    # Build output inside the vendored folders is derived data; drop it once no source remains there.
    for name in receipt["directories"]:
        folder = common.safe_path(root, name)
        if common.KITS_DIR not in folder.relative_to(root).parts or not folder.is_dir():
            continue
        for child in _GENERATED:
            output = folder / child
            if output.is_dir() and not output.is_symlink():
                shutil.rmtree(output)
    _prune(root, directories)
    report["removed"].sort()
    return {"integrated": False, **report}


def handle(name, args, project, state):
    root = Path(project).resolve()
    operation = name.removeprefix("integrate_")
    if operation == "plan":
        if common.safe_path(root, RECEIPT).exists():
            raise Fault("ALREADY_INTEGRATED", "A receipt exists. Run integrate status or remove.", 3)
        return _describe(build_plan(root, args))
    if operation == "apply":
        return apply(root, args)
    if operation == "status":
        return status(root)
    return remove(root, args)
