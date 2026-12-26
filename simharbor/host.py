"""Trusted local operations. Source paths, task definitions and lifetimes stay on the Mac."""

import contextlib
import re
from pathlib import Path

from . import assignment, build, devices, runtime, worker
from .common import atomic, locked, mkdir, parse_json, run
from .errors import Failure, require
from .session import FULL, Session, idle, provision
from .workspace import configure, prepare, workspace

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples/Beacon"


def bound(name, *, edit=False, device_only=False):
    scopes = {"device"} if device_only else FULL - {"edit"}
    if edit:
        require(not device_only, "choose --edit or --device-only")
        scopes = FULL
    session = Session(name, scopes, pin_task=True)
    if edit:
        state = session.state()
        require(state["config"].get("mode") == "copy" and state.get("task"), "assign a task on a copy first")
    return session


def assign(session, spec, experiment="default", recall=True, reviews=()):
    with locked(session.name):
        state = session.state()
        devices.verify(state)
        idle(state)
        return assignment.assign(state, spec, experiment=experiment, recall=recall, reviews=reviews)


def recover(session):
    """The exclusive lock prevents recovery from racing a live verification."""
    from .agent import interrupted

    with locked(session.name):
        state = session.state()
        return interrupted(state, assignment.read_task(state))


def export(session, destination, allow_unverified=False):
    with locked(session.name):
        state = session.state()
        task = assignment.read_task(state)
        result = assignment.diff(state, task)
        if not allow_unverified:
            from .agent import ensure_inputs

            if task["phase"] != "verified" or ensure_inputs(state, task) != task["attempts"][-1].get("source"):
                raise Failure("NOT_VERIFIED", "Verify these edits or export with --allow-unverified.", 3)
        require(result["files"], "no source changes")
        output = Path(destination).expanduser()
        with output.open("xb") as stream:
            stream.write(result["patch"].encode())
        return {"path": str(output.absolute()), "files": result["files"], "taskId": task["id"]}


def launch(session, env, arguments, wait):
    options = {}
    for entry in env:
        key, eq, value = entry.partition("=")
        require(eq and re.fullmatch("[A-Za-z_][A-Za-z_0-9]*", key) and key not in options, "NAME=VALUE")
        options[key] = value
    with locked(session.name):
        state = session.state()
        devices.verify(state)
        idle(state)
        return runtime.launch(state, env=options, arguments=arguments, wait=wait)


def media(session, files):
    """Local-only input paths. No RPC accepts a host file to read."""
    require(1 <= len(files) <= 64, "media count")
    paths = [Path(file).expanduser().resolve(strict=True) for file in files]
    require(all(path.is_file() for path in paths), "media files")
    with locked(session.name):
        state = session.state()
        if devices.verify(state) != "Booted":
            raise Failure("NOT_BOOTED", "Boot the simulator first.", 3)
        try:
            devices.sim("addmedia", state["udid"], *paths, timeout=360)
        except Failure as exc:
            if exc.code not in ("TIMEOUT", "COMMAND_FAILED"):
                raise
            raise Failure(
                "MEDIA_UNCONFIRMED",
                "Check the simulator library before another import.",
                4,
                written="unknown",
                reason=exc.code,
            ) from None
        return {"imported": len(paths)}


def install(session, package):
    with locked(session.name):
        state = session.state()
        devices.verify(state)
        idle(state)
        product = build.build(state, package=package)
        worker.rpc(state, "unbind")
        return runtime.install(state, product)


def inspect(session, stop_id, command=None, expression=None):
    """Terminal only. Raw LLDB responses must never enter the receipt database or the remote operation catalog."""
    require((command is None) != (expression is None), "choose one LLDB operation")
    with locked(session.name):
        state = session.state()
        devices.verify(state)
        return worker.rpc(state, "local", stopId=stop_id, command=command, expression=expression)


def lldb(session, arguments, dsym):
    with locked(session.name):
        state = session.state()
        devices.verify(state)
        idle(state)
        return runtime.native_lldb(state, arguments, dsym)


def fork(name, dest, start):
    """Clone a stopped device. Replicate the current source as a new independent copy, with no task rights."""
    require(name != dest, "fork name")
    from .common import checked_name

    checked_name(dest)
    with contextlib.ExitStack() as stack:
        for key in sorted([name, dest]):
            stack.enter_context(locked(key))
        state = devices.load(name)
        if devices.verify(state) != "Shutdown":
            raise Failure("SHUTDOWN_REQUIRED", f"Run 'harbor stop {name}' before cloning.", 3)
        worker.rpc(state, "close")
        cfg = state["config"].copy()
        if "source" in cfg:
            root = prepare(state)
            cfg["mode"] = "copy"
        clone = devices.initialize(dest, cfg, clone=state)
        if "source" in cfg:
            from .workspace import copy_source

            copy_source(root, workspace(clone), cfg)
        if state.get("installed"):
            installed = state["installed"].copy()
            old_app = Path(installed["app"])
            folder = mkdir(devices.path_for(dest) / "artifacts" / installed["buildId"])
            app = folder / old_app.name
            run(["ditto", old_app, app], timeout=180)
            installed["app"] = str(app)
            for key in ("pid", "identity", "started"):
                installed.pop(key, None)
            clone["product"] = {
                "id": installed["buildId"],
                "kind": "app",
                "status": "passed",
                "bundleId": installed["bundleId"],
                "app": str(app),
            }
            if installed.get("dsym"):
                target = app.with_suffix(".app.dSYM")
                run(["ditto", installed["dsym"], target], timeout=180)
                clone["product"]["dsym"] = str(target)
            clone["registerClone"] = True
        devices.save(clone)
        if start:
            devices.boot(clone)
        return devices.summary(clone, devices.verify(clone))


def exercise(name, profile, experiment, recall, device=None, runtime_version=None):
    """Seed a known defect in a freshly created, private example. Never patch an existing workspace."""
    session = provision(name, configure(EXAMPLE, profile=profile, mode="copy"), device, runtime_version)
    with locked(name):
        state = session.state()
        path = assignment.safe_source(workspace(state), "Sources/HarborStore.swift")
        content = path.read_bytes()
        original = b'UserDefaults.standard.set(value, forKey: "saved")'
        require(content.count(original) == 1, "the example fixture has changed")
        atomic(path, content.replace(original, original.replace(b"(value,", b"(false,")))
        spec = parse_json((ROOT / "examples/tasks/bookmark.json").read_bytes())
        assignment.assign(state, spec, experiment, recall)
    baseline = session.call("agent.verify")
    error = baseline["last"].get("failure", {})
    if not (
        baseline["phase"] == "failed"
        and error.get("code") == "ASSERTION_FAILED"
        and error.get("step") == 6
        and error.get("actual") == ["Save to journal"]
    ):
        raise Failure(
            "FIXTURE_NOT_REPRODUCED", "The example did not reproduce the intended failure.", 3, task=baseline
        )
    return {
        "name": name,
        "reproduced": True,
        "task": baseline,
        "example": f"./harbor loop {name} --example",
        "connect": f"./harbor mcp {name} --edit",
    }
