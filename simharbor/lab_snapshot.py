"""Attach the two-device lab to an immutable Cutleaf workspace revision."""

import hashlib
import os
import re
import shutil
from pathlib import Path

from . import workspace_store as store
from .common import checked_name, encode, home, mkdir, new_directory, parse_json, write_json
from .errors import Failure, require


def pin(name, at, ios_only):
    branch = store.Workspace(name)
    with store.connect() as db:
        revision, tree = branch.view(db, at)
    required = {"ios/simharbor.json", "ios/Resources/Coast.mp4"}
    if not ios_only:
        required.update({"android/app/build.gradle", "Media/Coast.mp4"})
    require(required <= tree.keys(), "a Cutleaf workspace rooted at examples/Cutleaf")
    return {"name": name, "revision": revision}


def folder(run):
    require(type(run) is str and re.fullmatch("[a-f0-9]{32}", run), "snapshot id")
    root = home() / "lab" / ("snapshot-" + run)
    require(root.resolve() == root, "owned lab snapshot directory")
    return root


def prepare(state):
    ref = state["workspace"]
    with new_directory(folder(state["run"])) as stage:
        branch = store.Workspace(ref["name"])
        branch.materialize(mkdir(stage / "source"), ref["revision"])
        mkdir(stage / "worker")
        write_json(stage / "owner.json", {"run": state["run"], "workspace": ref})


def owned(run, ref=None):
    root = folder(run)
    marker = root / "owner.json"
    require(
        marker.is_file() and not marker.is_symlink() and root.stat().st_mode & 0o077 == 0,
        "private snapshot marker",
    )
    data = parse_json(marker.read_bytes())
    require(data["run"] == run and (ref is None or data["workspace"] == ref), "original lab snapshot")
    for name in ("source", "worker"):
        require((root / name).is_dir() and not (root / name).is_symlink(), "snapshot directory")
    return root


def bind(run):
    # Called exactly once, in the launcher child, before initializing any workers.
    # The VM stays in the original lab home. Neither target sees a previous
    # checkout, credentials, app data or receipts from a different revision.
    root = owned(run)
    ref = parse_json((root / "owner.json").read_bytes())["workspace"]
    # Teardown must still work if the state database is offline.
    checked_name(ref["name"])
    require(
        set(ref) == {"name", "revision"} and re.fullmatch("[a-f0-9]{32}", ref["revision"]), "pinned workspace"
    )
    os.environ["SIMHARBOR_HOME"] = str(root / "worker")
    return root / "source", ref


def release(state):
    root = owned(state["run"], state["workspace"])
    require(
        not (root / "worker" / "android" / "device.json").exists()
        and not list((root / "worker" / "instances").glob("*/state.json")),
        "stopped snapshot devices",
    )
    shutil.rmtree(root)


def audit(source, manifest):
    seen = set()
    for path, data, executable in store.scan(source):
        record = [hashlib.sha256(data).hexdigest(), len(data), executable]
        if manifest.get(path) != record:
            raise Failure("WORKSPACE_DIVERGED", "The staged lab source changed. Stop and reopen the lab.", 3)
        seen.add(path)
    if seen != manifest.keys():
        raise Failure("WORKSPACE_DIVERGED", "The staged lab source is incomplete.", 3)


def collect(root, report, observations):
    """Only import artifacts from this exact host-owned acceptance run."""
    identity = report.get("evidenceId")
    require(type(identity) is str and re.fullmatch("[a-f0-9]{32}", identity), "acceptance evidence id")
    evidence = root / "worker" / "runs" / ("cutleaf-" + identity)
    artifacts = {"acceptance.json": encode(report).encode()}
    if observations:
        artifacts["touchrig.json"] = encode(observations).encode()
    for platform, entry in report["platforms"].items():
        require(platform in ("ios", "android"), "Cutleaf platform")
        files = {"png": "render.png", "mp4": "Cutleaf.mp4"}
        for ext, name in files.items():
            path = evidence / platform / name
            if ext == "mp4" and not entry.get("download", {}).get("verified"):
                continue
            if not path.exists() and entry["phase"] != "verified":
                continue
            if path.resolve() != path or not path.is_file() or path.stat().st_size > store.FILE_LIMIT:
                raise Failure("ARTIFACT_UNAVAILABLE", "Expected a private acceptance file up to 32 MiB.", 3)
            data = path.read_bytes()
            if ext == "mp4" and hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise Failure("DOCUMENT_CHANGED", "The acceptance movie changed before publication.", 3)
            if ext == "png":
                require(data.startswith(b"\x89PNG\r\n\x1a\n"), "PNG evidence")
            artifacts[platform + "." + ext] = data
    return artifacts


def verify(state, client, **options):
    from . import lab_verify

    ref = state["workspace"]
    root = owned(state["run"], ref)
    branch = store.Workspace(ref["name"])
    with store.connect() as db:
        _, manifest = branch.view(db, ref["revision"])
    with branch.running("cutleaf", ref["revision"]) as (job, _):
        audit(root / "source", manifest)
        observations = {}
        report = lab_verify.verify(client, observations=observations, **options)
        if "profile" in state:
            report["profile"] = state["profile"]
        audit(root / "source", manifest)
        artifacts = collect(root, report, observations)
        return {**branch.finish(job, report, artifacts), "workspace": ref["name"]}


def review(branch, run_id, out):
    """Export only the fixed, verified assets. Never recover inputs from the live branch."""
    from examples.Cutleaf.tools import showcase

    result = branch.result(run_id)
    targets = result.get("platforms", {})
    require(
        result["kind"] == "cutleaf"
        and result["phase"] == "verified"
        and set(targets) == {"ios", "android"}
        and all(
            p.get("phase") == "verified" and p.get("passed") and p.get("download", {}).get("verified")
            for p in targets.values()
        ),
        "a verified dual-platform lab workspace run",
    )
    destination = Path(out).expanduser().absolute()
    store.check_project_location(destination.resolve())
    with new_directory(destination) as stage, store.connect() as db:
        run = branch.receipt(db, run_id)
        files = parse_json(run["artifacts"])
        for key in ("ios.png", "android.png", "ios.mp4", "android.mp4", "touchrig.json", "acceptance.json"):
            require(key in files, "complete Cutleaf evidence")
            if key.endswith(".mp4"):
                platform = key.split(".")[0]
                require(files[key][0] == targets[platform]["sha256"], "verified export digest")
            (stage / key).write_bytes(store.get(db, files[key]))
        _, tree = branch.view(db, result["revision"])
        source = tree.get("Media/Coast.mp4")
        if source and source == tree.get("ios/Resources/Coast.mp4"):
            (stage / "Coast.mp4").write_bytes(store.get(db, source))
        showcase.render_workspace(stage, result, branch.name)
    return {
        "preview": str(destination / "index.html"),
        "runId": run_id,
        "revision": result["revision"],
        "current": result["current"],
    }
