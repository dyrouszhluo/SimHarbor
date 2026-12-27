"""Resolve installed iOS profiles. Only UUIDs paired with the original ownership label can be used."""

import platform
import re
import shutil
import time
import uuid

from .common import checked_name, home, mkdir, now, parse_json, run, sim, write_json
from .errors import Failure, require


def catalog():
    runtimes = parse_json(sim("list", "runtimes", "-j"))["runtimes"]
    available = [r for r in runtimes if r.get("isAvailable") and ".iOS-" in r["identifier"]]
    result = []
    for runtime in sorted(available, key=lambda r: tuple(map(int, r["version"].split("."))), reverse=True):
        types = runtime.get("supportedDeviceTypes", [])
        models = [
            {"name": t["name"], "id": t["identifier"]} for t in types if t["name"].startswith(("iPhone", "iPad"))
        ]
        if models:
            result.append({"version": runtime["version"], "id": runtime["identifier"], "models": models})
    return result


def resolve(profiles, model=None, runtime=None):
    for profile in profiles:
        if runtime and runtime not in (profile["version"], profile["id"]):
            continue
        for item in profile["models"]:
            if model is None and item["name"].startswith("iPhone") and "Duo" not in item["name"]:
                return profile, item
            if model in (item["name"], item["id"]):
                return profile, item
    raise Failure("PROFILE_MISSING", "No compatible iOS runtime and model. Run 'harbor devices'.", 3)


def doctor():
    from .rig import ENGINE

    tools = {name: shutil.which(name) for name in ("xcodebuild", "xcrun", "rsync", "bazelisk", "bazel", "docker")}
    tools["apploop"] = str(ENGINE / "bin/apploop") if (ENGINE / "bin/apploop").is_file() else None
    if not tools["bazelisk"]:
        from .build import bazel_tool

        try:
            tools["bazelisk"] = None if tools["bazel"] else bazel_tool()
        except Failure:
            pass
    result = {"system": platform.system(), "arch": platform.machine(), "tools": tools, "ready": False}
    if platform.system() != "Darwin":
        return {
            **result,
            "issue": "The iOS worker needs macOS with Xcode. Use 'harbor client' for an existing worker.",
        }
    try:
        result["xcode"] = run(["xcodebuild", "-version"]).replace("\n", " · ")
        profiles = catalog()
        result["runtimes"] = [r["id"] for r in profiles]
        profile, model = resolve(profiles)
        result["default"] = f"{model['name']} · iOS {profile['version']}"
        result["ready"] = True
    except Failure as exc:
        result["issue"] = exc.public()
    return result


def inventory():
    data = parse_json(sim("list", "devices", "-j"))
    return {entry["udid"].upper(): entry for group in data["devices"].values() for entry in group}


def registry():
    return mkdir(mkdir(home()) / "instances")


def path_for(name):
    path = registry() / checked_name(name)
    if path.is_symlink():
        raise Failure("UNSAFE_PATH", "The sandbox directory must not be a symbolic link.")
    return path


def initialize(name, config, model=None, runtime=None, clone=None, *, identity=None):
    path = path_for(name)
    if path.exists():
        raise Failure("ALREADY_EXISTS", f"{name} exists. Use 'harbor run {name}' to reuse it.")
    if clone:
        profile = {"version": clone["runtime"], "id": clone["runtimeId"]}
        device = {"name": clone["device"], "id": clone["deviceId"]}
    else:
        profile, device = resolve(catalog(), model, runtime)
    path.mkdir(mode=0o700)
    identity = identity or uuid.uuid4().hex
    label = f"SimHarbor-{name}-{identity[:12]}"
    state = {
        "version": 1,
        "name": name,
        "id": identity,
        "label": label,
        "device": device["name"],
        "deviceId": device["id"],
        "runtime": profile["version"],
        "runtimeId": profile["id"],
        "created": now(),
        "config": config,
    }
    if clone:
        state["parent"] = clone["id"]
    write_json(path / "state.json", state)
    try:
        value = (
            sim("clone", clone["udid"], label, timeout=180)
            if clone
            else sim("create", label, device["id"], profile["id"], timeout=120)
        )
        state["udid"] = str(uuid.UUID(value)).upper()
        save(state)
    except BaseException:
        # A timeout may occur *after* CoreSimulator commits the device. Keep it recoverable.
        matches = [u for u, item in inventory().items() if item["name"] == label]
        if len(matches) == 1:
            state["udid"] = matches[0]
            save(state)
        elif not matches:
            shutil.rmtree(path)
        raise
    return state


def save(state):
    write_json(path_for(state["name"]) / "state.json", state)


def load(name, expected=None):
    path = path_for(name) / "state.json"
    if not path.is_file():
        raise Failure("NOT_FOUND", f"No managed sandbox named {name}. Run 'harbor ls'.", 3)
    state = parse_json(path.read_bytes())
    if (
        not isinstance(state, dict)
        or state.get("version") != 1
        or state.get("name") != name
        or not re.fullmatch("[0-9a-f]{32}", str(state.get("id")))
        or state.get("label") != f"SimHarbor-{name}-{state['id'][:12]}"
    ):
        raise Failure("INVALID_STATE", "Sandbox metadata failed its identity check.", 4)
    if expected and expected != state["id"]:
        raise Failure("INSTANCE_CHANGED", "The sandbox was replaced. Reconnect to the new instance.", 3)
    return state


def verify(state, devices=None, allow_missing=False):
    devices = inventory() if devices is None else devices
    udid = state.get("udid")
    if not udid:
        matches = [u for u, d in devices.items() if d["name"] == state["label"]]
        if len(matches) == 1:
            udid = state["udid"] = matches[0]
            save(state)
    if udid is not None:
        require(re.fullmatch(r"[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12}", udid), "stored UDID")
    device = devices.get(udid)
    if device is None:
        if allow_missing:
            return "Missing"
        raise Failure("DEVICE_MISSING", "The managed simulator is missing. Remove and recreate this sandbox.", 3)
    if device["name"] != state["label"]:
        raise Failure("OWNERSHIP_MISMATCH", "The simulator label changed. No device operation was performed.", 4)
    return device["state"]


def boot(state):
    sim("bootstatus", state["udid"], "-b", timeout=240)
    if state.get("registerClone"):
        # Some CoreSimulator versions initially return the parent's Launch Services paths.
        # Reinstall the child's own copy without uninstalling or touching either data directory.
        from . import runtime

        runtime.install(state, state["product"])
        runtime.container(state)
        runtime.container(state, "data")
        state.pop("registerClone", None)
        save(state)


def shutdown(state):
    if verify(state) != "Shutdown":
        sim("shutdown", state["udid"], timeout=90)
        deadline = time.monotonic() + 60
        while verify(state) != "Shutdown":
            if time.monotonic() > deadline:
                raise Failure("TIMEOUT", "The simulator did not shut down.", 4)
            time.sleep(0.3)


def summary(state, status):
    return {
        k: state.get(k) for k in ("name", "id", "device", "runtime", "udid", "created", "installed", "lastBuild")
    } | {"state": status, "profile": state["config"].get("profile"), "builder": state["config"]["kind"]}


def list_all():
    devices = inventory()
    result = []
    for path in sorted(registry().iterdir()):
        if (path / "state.json").is_file():
            try:
                state = load(path.name)
                result.append(summary(state, verify(state, devices, allow_missing=True)))
            except Failure as exc:
                result.append({"name": path.name, "error": exc.public()})
    return result
