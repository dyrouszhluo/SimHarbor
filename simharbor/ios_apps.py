"""Terminal-only controls for the registered Simulator. No arbitrary bundle or device selectors."""

import plistlib
import re
from pathlib import Path

from . import devices, runtime, worker
from .common import locked, run, sim
from .errors import Failure, require
from .session import idle
from .workspace import BUNDLE


def inventory(udid):
    # listapps emits an OpenStep plist. Convert in memory without exposing paths, entitlements or environment.
    try:
        raw = sim("listapps", udid, binary=True)
        data = run(["/usr/bin/plutil", "-convert", "binary1", "-o", "-", "-"], stdin=raw, binary=True)
        apps = plistlib.loads(data)
        if type(apps) is not dict or any(type(k) is not str or type(v) is not dict for k, v in apps.items()):
            raise ValueError
        return apps
    except (Failure, OSError, TypeError, ValueError, plistlib.InvalidFileException):
        raise Failure("APP_LIST_UNAVAILABLE", "Could not read the simulator app inventory.", 3) from None


def user_app(bundle, info):
    return (
        isinstance(bundle, str)
        and BUNDLE.fullmatch(bundle)
        and not (bundle.lower() + ".").startswith(("com.apple.", "apple."))
        and info.get("CFBundleIdentifier") == bundle
        and info.get("ApplicationType") == "User"
    )


def list_apps(state):
    bound = (state.get("installed") or {}).get("bundleId")
    apps = []
    for bundle, info in sorted(inventory(state["udid"]).items()):
        if not user_app(bundle, info):
            continue
        row = {"bundleId": bundle, "bound": bundle == bound}
        for key, field in (("CFBundleShortVersionString", "version"), ("CFBundleVersion", "build")):
            value = info.get(key)
            if isinstance(value, str) and re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,63}", value):
                row[field] = value
        apps.append(row)
    return {"apps": apps}


def clear_binding(state, bundle, removed):
    state.pop("installed", None)
    state.pop("registerClone", None)
    devices.save(state)
    return {"bundleId": bundle, "removed": removed, "installed": False, "nextOperation": "app.install"}


def absent(bundle, apps):
    if bundle in apps:
        return False
    for key, info in apps.items():
        if bundle.lower() in (key.lower(), str(info.get("CFBundleIdentifier", "")).lower()):
            raise Failure("BUNDLE_MISMATCH", "Cannot confirm the installed bundle ID.", 3)
    return True


def uninstall(state, confirmation):
    app = runtime.installed(state)
    bundle = app["bundleId"]
    if confirmation != bundle:
        raise Failure("BUNDLE_MISMATCH", "Confirm the exact bound bundle ID shown by harbor status.", 3)
    udid = state["udid"]
    apps = inventory(udid)
    if absent(bundle, apps):
        # Recover a previous interruption after simctl committed but before the local receipt was saved.
        worker.rpc(state, "unbind")
        return clear_binding(state, bundle, False)
    if not user_app(bundle, apps[bundle]):
        raise Failure("BUNDLE_MISMATCH", "The bound ID is not a confirmed user app.", 3)
    # PID validation alone is insufficient for a stopped or externally replaced installation.
    name = app["executable"]
    require(Path(name).name == name and name not in ("", ".", ".."), "bound executable")
    executable = runtime.container(state) / name
    if (
        not executable.is_file()
        or executable.is_symlink()
        or runtime.binary_digest(executable) != app.get("binary")
    ):
        raise Failure("TARGET_MISMATCH", "The installed executable changed. No app was removed.", 3)
    worker.rpc(state, "unbind")
    if app.get("pid"):
        runtime.terminate(state)
    try:
        sim("uninstall", udid, bundle, timeout=90)
        if absent(bundle, inventory(udid)):
            return clear_binding(state, bundle, True)
    except Failure:
        pass
    raise Failure(
        "UNINSTALL_UNCONFIRMED",
        "Check list-apps before retrying. The local binding was retained.",
        3,
        written="unknown",
    )


def local(session, args):
    with locked(session.name):
        state = session.state()
        udid = state.get("udid")
        # Destructive commands must not adopt a device through label-only recovery.
        if not udid:
            raise Failure("DEVICE_MISSING", "No registered simulator UDID. Check harbor status.", 3)
        if args.cmd != "list-apps":
            if state.get("task"):
                raise Failure("TASK_ACTIVE", "Use a development simulator outside the frozen task.", 3)
            if args.cmd == "reset-keychain" and args.confirm_udid != udid:
                raise Failure("UDID_MISMATCH", "Confirm the exact simulator UDID shown by harbor status.", 3)
        if devices.verify(state) != "Booted" or state.get("registerClone"):
            raise Failure("NOT_BOOTED", "Boot the simulator first.", 3)
        if args.cmd == "list-apps":
            return list_apps(state)
        idle(state)
        if args.cmd == "uninstall":
            return uninstall(state, args.confirm_bundle)
        require(args.cmd == "reset-keychain", "app command")
        try:
            sim("keychain", udid, "reset", timeout=60)
        except Failure:
            raise Failure(
                "KEYCHAIN_UNCONFIRMED",
                "Could not confirm the reset. Check keychain support and app behavior before retrying.",
                3,
                written="unknown",
            ) from None
        return {"reset": True, "scope": "simulator", "name": session.name}
