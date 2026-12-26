"""One project snapshot, independent devices and optionally one coding driver per device."""

import shutil
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import assignment, devices, driver, host
from .common import atomic, checked_name, home, mkdir, parse_json, write_json
from .errors import Failure, require
from .session import manage, provision
from .workspace import copy_source, fingerprint


def relocate(item, source, destination):
    if isinstance(item, dict):
        return {k: relocate(v, source, destination) for k, v in item.items()}
    if isinstance(item, list):
        return [relocate(v, source, destination) for v in item]
    if isinstance(item, str) and item.startswith(str(source) + "/"):
        return str(destination) + item[len(str(source)) :]
    return item


def archive(state, destination):
    """Retain evidence and patches, never the full original.json source snapshot."""
    source = assignment.directory(state)
    mkdir(destination)
    for trace in source.glob("driver-*.json"):
        if trace.is_file() and not trace.is_symlink():
            shutil.copyfile(trace, destination / trace.name)
    for attempt in source.iterdir():
        if not attempt.is_dir() or not attempt.name.isdecimal() or attempt.is_symlink():
            continue
        for path in attempt.rglob("*"):
            if not path.is_file() or path.is_symlink() or path.suffix not in (".json", ".png", ".patch"):
                continue
            output = destination / path.relative_to(source)
            mkdir(output.parent)
            if path.suffix == ".json":
                write_json(output, relocate(parse_json(path.read_bytes()), source, destination))
            else:
                shutil.copyfile(path, output)
    return source


def collect(session, result, destination):
    state = session.state()
    task = assignment.read_task(state)
    source = archive(state, destination)
    attempts = task["attempts"]
    result.update(phase=task["phase"], attempts=len(attempts), digest=task["digest"], evidence=str(destination))
    if attempts:
        result["initialSource"] = attempts[0].get("source")
        result["last"] = relocate(attempts[-1], source, destination)
        if "error" not in result:
            result["status"] = attempts[-1]["status"]
    if task["phase"] == "edited":
        # A stopped driver may have made a useful change *after* the last attempt.
        diff = assignment.diff(state, task)
        if diff["files"]:
            path = destination / "unverified.patch"
            atomic(path, diff["patch"].encode())
            result["unverifiedPatch"] = str(path)
    if "driver" in result:
        result["driver"] = relocate(result["driver"], source, destination)


def failure(exc):
    return exc.public() if isinstance(exc, Failure) else {"code": "IO_ERROR", "message": str(exc)}


def evaluate(index, device, record, cfg, spec, runtime, experiment, recall, snapshot, options):
    identity = uuid.uuid4().hex
    name = "run-" + uuid.uuid4().hex[:20]
    result = {"name": name, "instance": identity, "device": device, "status": "blocked", "removed": False}
    assigned = False
    try:
        session = provision(name, cfg, device, runtime, start=False, snapshot=snapshot, identity=identity)
        session.call("boot")
        state = session.state()
        result.update(device=state["device"], runtime=state["runtime"])
        host.assign(session, spec, experiment, recall)
        assigned = True
        baseline = session.call("agent.verify")
        # Avoid model calls for healthy baselines, infrastructure failures or exhausted budgets.
        if options and baseline["phase"] == "failed":
            outcome = driver.loop(session, **options)
            result["driver"] = {k: outcome[k] for k in ("steps", "reads", "readBytes", "hintFirst", "trace")}
    except (Failure, OSError) as exc:
        result["error"] = failure(exc)
    finally:
        if assigned:
            try:
                collect(session, result, record / str(index))
            except (Failure, OSError) as exc:
                result.update(status="blocked", archiveError=failure(exc))
        if (devices.path_for(name) / "state.json").is_file():
            try:
                # If the archive failed, retain the copy for local recovery but stop its workers.
                action = "stop" if "archiveError" in result else "rm"
                manage(name, action, discard=True, identity=identity)
                result["removed"] = action == "rm"
            except (Failure, OSError) as exc:
                result["cleanupError"] = str(exc)
    return result


def matrix(cfg, spec, models, runtime, jobs, experiment, recall, *, options=None):
    assignment.validate_task(spec)
    checked_name(experiment)
    require(cfg.get("mode") == "copy", "matrix needs a project")
    require(1 <= len(models) <= 32 and 1 <= jobs <= 4, "at most 32 devices and 4 concurrent jobs")
    if options:
        driver.validate_options(**options)
    profiles = devices.catalog()
    for model in models:
        devices.resolve(profiles, model, runtime)
    record = mkdir(home() / "runs" / uuid.uuid4().hex)
    with tempfile.TemporaryDirectory(dir=record) as temp:
        snapshot = copy_source(Path(cfg["source"]), Path(temp) / "snapshot", cfg)
        baseline = fingerprint(snapshot)
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            tasks = [
                pool.submit(
                    evaluate, index, device, record, cfg, spec, runtime, experiment, recall, snapshot, options
                )
                for index, device in enumerate(models)
            ]
            rows = [task.result() for task in tasks]
    same_inputs = all(r.get("initialSource") == baseline for r in rows)
    verified = all(r["status"] == "verified" for r in rows)
    report = {
        "passed": same_inputs and verified and all(r["removed"] for r in rows),
        "mode": "coding" if options else "verify",
        "experiment": experiment,
        "source": baseline,
        "sameInputs": same_inputs,
        "sameSolution": len({r["last"]["source"] for r in rows}) == 1 if verified and same_inputs else None,
        "results": rows,
        "report": str(record / "matrix.json"),
    }
    write_json(record / "matrix.json", report)
    return report
