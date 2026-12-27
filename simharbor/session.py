"""Pinned, transport-independent control plane. No lifecycle or arbitrary shell RPCs."""

import os
import shutil
import stat
from pathlib import Path

from . import PROTOCOL, __version__, build, devices, history, interactions, rig, runtime, worker
from .common import locked, tail
from .contract import OPS, details, validate
from .errors import Failure, require
from .touchrig.reports import redact
from .workspace import copy_source, prepare, workspace

FULL = frozenset(("device", "build", "debug", "task", "edit"))


def idle(state):
    status = worker.debug(state)
    if status["state"] in ("running", "stopped", "attaching"):
        raise Failure("DEBUGGER_ATTACHED", "Detach the debugger before replacing or restarting this process.", 3)


def description(state, status, scopes, schemas=False):
    cfg = state["config"]
    result = {
        "protocol": PROTOCOL,
        "version": __version__,
        "platform": "ios",
        "sandbox": devices.summary(state, status),
        "scopes": sorted(scopes),
        "sourceMode": cfg.get("mode"),
        "capabilities": {},
        "unavailable": {},
        "plugins": {},
    }
    if cfg["kind"] in ("xcode", "bazel"):
        result["project"] = {k: cfg[k] for k in ("kind", "scheme", "target", "configuration", "path") if k in cfg}
        if cfg.get("workspaceRef"):
            result["workspaceRef"] = cfg["workspaceRef"]
    if status == "Booted":
        result["recording"] = worker.rpc(state, "video", action="status")
        style = devices.sim("ui", state["udid"], "appearance", check=False)
        if style in ("light", "dark"):
            result["appearance"] = style
    if status == "Booted" and (state.get("installed") or {}).get("pid"):
        debug = worker.debug(state)
        result["debug"] = debug
        if debug["state"] != "stopped":
            for channel in cfg.get("touchrig", []):
                try:
                    info = runtime.sdk(state, channel, timeout=1.5)
                    if channel == "runtime":
                        result["plugins"][channel] = {
                            "actions": info["actions"],
                            "arguments": info.get("actionSpecs", {}),
                            "endpoints": list(info["network"]),
                            "storage": list(info["storage"]),
                        }
                    else:
                        result["plugins"][channel] = {"characteristics": list(info["characteristics"])}
                except Failure as exc:
                    result["unavailable"][channel] = exc.code
    providers = rig.availability(state) if "debug" in scopes else {}
    for name, op in OPS.items():
        if op.scope not in scopes:
            continue
        reason = None
        if name.startswith("touchrig."):
            if not providers.get(name):
                reason = "Start a Debug app with the current RuntimeKit stream or open an existing recording."
        elif op.provider == "touchrig" and name.split(".")[0] not in result["plugins"]:
            reason = "Requires a running app with the opted-in TouchRig provider."
        elif name in ("build", "run") and cfg["kind"] == "device":
            reason = "No build profile."
        elif name == "test" and not (cfg["kind"] == "xcode" or cfg.get("tests")):
            reason = "No test target configured."
        elif name == "app.install" and not state.get("product"):
            reason = "Build the app first."
        elif name == "review.freeze" and not (state.get("installed") or {}).get("pid"):
            reason = "Launch an app to capture a review."
        elif name == "agent.verify" and "build" not in scopes:
            reason = "Requires build scope."
        elif name.startswith("agent.") and not state.get("task"):
            reason = "Start a task on the host first."
        elif op.scope == "edit" and cfg.get("mode") != "copy":
            reason = "Editing requires an independent copy."
        elif name.startswith(("app.", "ui.")) and not state.get("installed") and name != "app.install":
            reason = "Install a product first."
        elif status != "Booted" and name not in (
            "describe",
            "status",
            "boot",
            "build",
            "build.log",
            "events",
            "agent.context",
            "agent.files",
            "agent.read",
            "agent.create",
            "agent.diff",
            "agent.patch",
            "agent.scenario",
            "agent.evidence",
        ):
            reason = "Boot the simulator first."
        if reason:
            result["unavailable"][name] = reason
        else:
            result["capabilities"][name] = (
                {
                    "provider": op.provider,
                    "description": op.description,
                    "inputSchema": op.inputs,
                    **details(name),
                }
                if schemas
                else op.provider
            )
    return result


def current_log(state, lines=60):
    attempt = state.get("lastBuild") or {}
    path = attempt.get("log")
    content = tail(Path(path), 32000).splitlines() if path else []
    return {
        "attempt": attempt.get("id"),
        "status": attempt.get("status"),
        "lines": redact([line[:900] for line in content[-lines:]]),
    }


def run_app(state, *, launch_options=None):
    idle(state)
    product = build.build(state)
    # A same-bundle reinstall also invalidates XCTest's application proxy.
    worker.rpc(state, "unbind")
    runtime.install(state, product)
    return {"build": product, **runtime.launch(state, **(launch_options or {}))}


def dispatch(state, name, args, scopes=FULL):
    if name.startswith("touchrig."):
        return rig.invoke(state, name, args)
    if name == "boot":
        devices.boot(state)
        return {"state": "Booted"}
    if name == "debug":
        if args["action"] == "launch":
            from .touchrig.debugger import validate as validate_debug
            from .workspace import inside, workspace

            params = {"stopOnEntry": True, **args.get("params", {})}
            validate_debug("attach", params)
            for point in params.get("breakpoints", []):
                if "path" in point:
                    require(inside(workspace(state), point["path"]).is_file(), "breakpoint path")
            idle(state)
            worker.rpc(state, "unbind")
            runtime.launch(state, wait=True)
            return worker.debug(state, "attach", params)
        return worker.debug(state, **args)
    if name.startswith("video."):
        return worker.rpc(state, "video", action=name[6:], **args)
    if name == "run":
        return run_app(state)
    if name in ("build", "test"):
        idle(state)
        if name == "test":
            worker.rpc(state, "unbind")
            try:
                return build.build(state, test=True)
            finally:
                # XCTest may relaunch a different binary with its own PID and launch environment.
                if state.get("product") and state.get("installed"):
                    runtime.install(state, state["product"])
                    runtime.launch(state)
        return build.build(state)
    if name in ("app.install", "app.launch", "app.terminate"):
        idle(state)
        if name == "app.install":
            if not state.get("product"):
                raise Failure("NO_PRODUCT", "Build an app first.", 3)
            worker.rpc(state, "unbind")
            return runtime.install(state, state["product"])
        return runtime.launch(state) if name == "app.launch" else runtime.terminate(state)
    if name.startswith("review."):
        from . import review

        return review.invoke(state, name, args)
    if name.startswith("agent."):
        from . import agent

        return agent.invoke(state, name, args, scopes)
    if name == "flow":
        from . import flows

        return flows.run_flow(state, args["steps"])
    if name not in ("screenshot", "app.logs", "app.status"):
        worker.require_running(worker.debug(state))
    return interactions.interaction(state, name, args)


# These calls operate only on the frozen task, its private source copy or recorded
# evidence. They need the instance lock and identity, but never need CoreSimulator.
WORKSPACE_CALLS = frozenset(
    {
        "agent.context",
        "agent.files",
        "agent.read",
        "agent.create",
        "agent.patch",
        "agent.diff",
        "agent.scenario",
        "agent.evidence",
    }
)


class Session:
    def __init__(self, name, scopes=FULL, identity=None, pin_task=False):
        state = devices.load(name, identity)
        self.identity = state["id"]
        self.name = name
        self.pin_task = pin_task
        self.task_id = state.get("task")
        self.scopes = frozenset(scopes)
        require("device" in self.scopes and self.scopes <= FULL, "scopes")

    def state(self):
        state = devices.load(self.name, self.identity)
        if self.pin_task and state.get("task") != self.task_id:
            raise Failure("TASK_CHANGED", "The host changed the assignment. Reconnect to the sandbox.", 3)
        return state

    def frame(self):
        state = self.state()
        if devices.verify(state) != "Booted":
            raise Failure("NOT_BOOTED", "Start the device to read its screen.", 3)
        return interactions.frame(state)

    def call(self, name, args=None, request_id=None):
        if type(name) is not str or name not in OPS or OPS[name].scope not in self.scopes:
            raise Failure("UNAVAILABLE", "Unknown operation or scope. Call describe.", 3)
        args = {} if args is None else args
        validate(args, OPS[name].inputs)
        if name.startswith("touchrig."):
            rig.validate(name, args)
        if name in ("events", "build.log", "status"):
            state = self.state()
            if name == "events":
                return history.events(state, **args)
            if name == "build.log":
                return current_log(state, **args)
            return devices.summary(state, devices.verify(state, allow_missing=True))
        with locked(self.name):
            state = self.state()
            if name in WORKSPACE_CALLS:

                def offline():
                    return dispatch(state, name, args, self.scopes)

                if OPS[name].writes:
                    return history.execute(state, name, args, request_id, offline)
                return offline()
            status = devices.verify(state)
            if name == "describe":
                return description(state, status, self.scopes, **args)
            if state.get("registerClone") and name != "boot":
                raise Failure("NOT_BOOTED", "Call boot to register the cloned app on the new device.", 3)
            if (
                status != "Booted"
                and name not in ("build", "boot")
                and not name.startswith("agent.")
                and not rig.stored(name, args)
            ):
                raise Failure("NOT_BOOTED", f"Simulator state is {status}. Call boot.", 3)

            def perform():
                return dispatch(state, name, args, self.scopes)

            read_only = (
                name == "debug"
                and (
                    args["action"] in ("status", "threads", "stack", "scopes", "variables")
                    or args["action"] == "breakpoints"
                    and "breakpoints" not in args.get("params", {})
                )
                or name == "gatt"
                and args["action"] == "inspect"
                or name == "touchrig.watch"
                and args["operation"] not in ("start", "stop")
            )
            if OPS[name].writes and not read_only:
                return history.execute(state, name, args, request_id, perform)
            return perform()


def provision(
    name, cfg, model=None, runtime_version=None, reuse=False, start=True, *, snapshot=None, identity=None
):
    if snapshot is not None:
        require(not reuse and cfg.get("mode") == "copy", "snapshot needs a fresh source copy")
    with locked(name):
        if reuse and devices.path_for(name).exists():
            state = devices.load(name)
            if (
                cfg != state["config"]
                or model
                and model not in (state["device"], state["deviceId"])
                or runtime_version
                and runtime_version not in (state["runtime"], state["runtimeId"])
            ):
                raise Failure(
                    "PROFILE_CONFLICT", "This name is bound to another configuration. Choose another name."
                )
            devices.verify(state)
        else:
            state = devices.initialize(name, cfg, model, runtime_version, identity=identity)
        if snapshot is not None:
            copy_source(snapshot, workspace(state), cfg)
        elif cfg.get("mode") == "copy":
            prepare(state)
        if start:
            devices.boot(state)
        return Session(name, identity=state["id"])


def remove_contents(path):
    # Bazel repository trees can be read-only. Never chmod symlink targets or hard-linked files.
    for base, _, _ in os.walk(path, followlinks=False):
        folder = Path(base)
        if folder.is_symlink():
            raise Failure("UNSAFE_PATH", "A sandbox directory was replaced.", 4)
        permissions = folder.stat().st_mode
        if not permissions & stat.S_IWUSR:
            folder.chmod(permissions | stat.S_IWUSR | stat.S_IXUSR)
    # Delete the metadata last so interrupted removal can be retried.
    for child in path.iterdir():
        if child.name == "state.json":
            continue
        if child.is_symlink() or not child.is_dir():
            child.unlink()
        else:
            shutil.rmtree(child)
    (path / "state.json").unlink(missing_ok=True)
    path.rmdir()


def manage(name, action, discard=False, *, identity=None):
    """These host-only operations cannot be invoked through the agent, web page or Docker service."""
    with locked(name):
        state = devices.load(name, identity)
        status = devices.verify(state, allow_missing=action == "rm")
        if action == "rm" and state["config"].get("mode") == "copy" and not discard:
            raise Failure(
                "COPY_PROTECTED", "Export any edits first. Pass --discard to delete the independent copy too."
            )
        worker.rpc(state, "close")
        if status != "Missing":
            devices.shutdown(state)
        if action == "stop":
            if state.get("installed"):
                state["installed"].pop("pid", None)
                devices.save(state)
            return {"name": name, "state": "Shutdown"}
        if action == "reset":
            devices.verify(state)
            devices.sim("erase", state["udid"], timeout=180)
            state.pop("installed", None)
            state.pop("registerClone", None)
            devices.save(state)
            devices.boot(state)
            return {"name": name, "state": "Booted", "erased": True}
        require(action == "rm", "action")
        build.shutdown_bazel(state)
        if status != "Missing":
            devices.verify(state)
            devices.sim("delete", state["udid"], timeout=90)
        if devices.verify(state, allow_missing=True) != "Missing":
            raise Failure("DELETE_PENDING", "The simulator still exists. Metadata preserved.", 4)
        remove_contents(devices.path_for(name))
        return {"removed": name, "udid": state.get("udid")}
