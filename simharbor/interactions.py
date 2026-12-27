"""Typed interactions, bounded observations, and assertions over actual state."""

import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from . import runtime
from .common import mkdir, sim
from .devices import path_for
from .errors import Failure, require
from .notifications import encoded_payload
from .video import record
from .worker import debug, require_running, rpc


def screenshot(state, destination=None):
    path = destination or (mkdir(path_for(state["name"]) / "captures") / (uuid.uuid4().hex + ".png"))
    sim("io", state["udid"], "screenshot", "--type=png", path)
    return {"path": str(path), "size": path.stat().st_size}


def frame(state):
    # Some simctl versions treat "-" as a filename despite the help text.
    with tempfile.TemporaryDirectory(prefix="frame-", dir=path_for(state["name"])) as folder:
        path = Path(folder) / "screen.jpg"
        sim("io", state["udid"], "screenshot", "--type=jpeg", path, timeout=10)
        return path.read_bytes()


def tree(state, compact=False, limit=500, **options):
    result = rpc(state, "ui", command={"action": "tree"})
    all_nodes = result["nodes"]
    query = options.get("filter", "").casefold()
    nodes = []
    for node in all_nodes:
        if compact and not (node["id"] or node["label"]):
            continue
        if query and query not in " ".join([node["id"], node["label"], node.get("value", "")]).casefold():
            continue
        nodes.append(
            {
                k: v
                for k, v in node.items()
                if not (compact and k in ("frame", "parent", "enabled") or (query and k == "parent"))
            }
        )
    return {
        "nodes": nodes[:limit],
        "screen": result["screen"],
        "total": len(all_nodes),
        "truncated": result["truncated"] or len(nodes) > limit,
    }


def matches(row, args):
    return all(
        row.get(field) == args[key]
        for key, field in (("target", "id"), ("label", "label"), ("value", "value"))
        if key in args
    )


def read_path(data, key):
    """Use exact paths, including literal dots in registered endpoint and storage names."""
    if key in ("route", "login.status", "login.alias"):
        return data["route"] if key == "route" else data["login"][key.split(".")[1]]
    namespace, _, name = key.partition(".")
    if namespace == "storage" and name in data["storage"]:
        return data["storage"][name]
    if namespace == "network":
        endpoint, _, metric = name.rpartition(".")
        if endpoint in data["network"] and metric in ("hits", "misses", "outcome"):
            return data["network"][endpoint][metric]
    raise Failure("UNKNOWN_FIELD", "The app did not register this public state path.", 2, field=key)


def wait_for(state, op, args):
    deadline = time.monotonic() + args.get("timeoutMs", 5000) / 1000
    if op == "ui.wait":
        require(args.get("target") or args.get("label"), "wait selector")
    else:
        require(
            0 < len(args["where"]) <= 16
            and all(type(v) in (str, bool, int, type(None)) for v in args["where"].values()),
            "where",
        )
    while True:
        if op == "ui.wait":
            snapshot = tree(state)
            found = [row for row in snapshot["nodes"] if matches(row, args)]
            if not found and args.get("gone") and snapshot["truncated"]:
                raise Failure("INCOMPLETE_TREE", "Cannot prove absence in a truncated tree.", 3)
            if bool(found) != args.get("gone", False):
                return {"matched": True, "count": len(found), "element": found[0] if found else None}
            actual = [
                row.get("label")
                for row in snapshot["nodes"]
                if row.get("label") and (not args.get("target") or row["id"] == args["target"])
            ][:14]
            expected = {k: v for k, v in args.items() if k != "timeoutMs"}
        else:
            # RuntimeKit may need a fresh main-thread heartbeat after LLDB
            # resumes. Let the read use the caller's remaining budget instead
            # of failing at the SDK's default five seconds during that wait.
            remaining = max(0.001, min(60, deadline - time.monotonic()))
            data = runtime.sdk(state, "runtime", timeout=remaining, paused=lambda: require_running(debug(state)))
            expected = args["where"]
            actual = {k: read_path(data, k) for k in expected}
            if all(type(actual[k]) is type(v) and actual[k] == v for k, v in expected.items()):
                return {"matched": True, "observed": actual}
        if time.monotonic() >= deadline:
            raise Failure(
                "ASSERTION_FAILED",
                f"{op} did not match before its deadline.",
                1,
                expected=expected,
                actual=actual,
            )
        time.sleep(0.15)


def settle(state, stableMs=300, timeoutMs=5000):
    require(timeoutMs >= stableMs, "stability window")
    deadline = time.monotonic() + timeoutMs / 1000
    prior, since, samples = None, 0.0, 0
    while time.monotonic() <= deadline:
        current = tree(state)
        samples += 1
        if current != prior:
            prior, since = current, time.monotonic()
        elif time.monotonic() - since >= stableMs / 1000:
            return {
                "stable": True,
                "samples": samples,
                "total": current["total"],
                "truncated": current["truncated"],
            }
        time.sleep(0.1)
    raise Failure("UI_NOT_STABLE", "The accessibility tree kept changing. Wait for a specific element.", 3)


def scroll_to(state, args):
    require(("target" in args) != ("label" in args), "one target ID or one label")
    selector = {k: args[k] for k in ("target", "label") if k in args}
    maximum = args.get("maxSwipes", 4)
    for swipes in range(maximum + 1):
        try:
            rpc(state, "ui", command={"action": "check", **selector})
            return {"matched": True, "swipes": swipes, **selector}
        except Failure as exc:
            if swipes:
                exc.details["swipes"] = swipes
                if exc.details.get("written") == "none":
                    exc.details["written"] = "partial"
            if swipes == maximum or exc.code not in ("ELEMENT_NOT_FOUND", "ELEMENT_NOT_HITTABLE"):
                raise
        rpc(state, "ui", command={"action": "swipe", "direction": args.get("direction", "up")})


def post_action(state, observe):
    """Summarize a delivered gesture. Missing observations are never a reason to tap again."""
    result = {}
    if "targets" in observe:
        targets = set(observe["targets"])
        snapshot = tree(state)
        result["elements"] = [
            {key: node[key] for key in ("id", "label", "value", "enabled") if key in node}
            for node in snapshot["nodes"]
            if node["id"] in targets
        ][:24]
        result["truncated"] = (
            snapshot["truncated"] or sum(node["id"] in targets for node in snapshot["nodes"]) > 24
        )
    if "fields" in observe:
        data = runtime.sdk(state, "runtime", paused=lambda: require_running(debug(state)))
        result["fields"] = {key: read_path(data, key) for key in observe["fields"]}
    return result


def privacy(state, args):
    """A successful simctl change can terminate the app. Never repeat the change to observe it."""
    app = runtime.installed(state)
    sim("privacy", state["udid"], args["action"], args["service"], app["bundleId"])
    try:
        # A termination signal can arrive just after simctl returns.
        if app.get("pid"):
            for _ in range(10):
                if not runtime.alive(app["pid"]):
                    break
                time.sleep(0.05)
        observed = runtime.process_status(state, waitMs=0)
    except (Failure, OSError, ValueError) as exc:
        return {
            "ok": True,
            "appState": "unknown",
            "nextOperation": "app.status",
            "observationError": {"code": exc.code if isinstance(exc, Failure) else "LOCAL_ERROR"},
        }
    result = {"ok": True, "appState": observed["state"]}
    if observed["state"] != "running":
        crashed = observed.get("diagnosis", {}).get("code") == "APP_CRASHED"
        result["nextOperation"] = "app.status" if crashed else "app.launch"
    return result


def biometric(udid, action):
    # No user-supplied Darwin notification name, executable or command arguments.
    enrollment = "com.apple.BiometricKit.enrollmentChanged"
    scans = {
        "faceMatch": "pearl.match",
        "faceNoMatch": "pearl.nomatch",
        "touchMatch": "fingerTouch.match",
        "touchNoMatch": "fingerTouch.nomatch",
    }
    if action in scans:
        sim("spawn", udid, "notifyutil", "-p", "com.apple.BiometricKit_Sim." + scans[action])
        return {"ok": True, "posted": action}
    require(action in ("enroll", "unenroll"), "biometric action")
    value = "1" if action == "enroll" else "0"
    sim("spawn", udid, "notifyutil", "-s", enrollment, value, "-p", enrollment)
    if sim("spawn", udid, "notifyutil", "-g", enrollment, check=False) != f"{enrollment} {value}":
        raise Failure(
            "SETTING_UNCONFIRMED", "Could not confirm biometric enrollment state.", 3, written="unknown"
        )
    return {"ok": True, "enrolled": value == "1"}


def interaction(state, op, args):
    udid = state["udid"]
    if op in ("ui.wait", "runtime.wait"):
        return wait_for(state, op, args)
    if op == "ui.settle":
        return settle(state, **args)
    if op == "ui.scrollTo":
        return scroll_to(state, args)
    if op == "ui.tree":
        return tree(state, **args)
    if op.startswith("ui."):
        if op in ("ui.tap", "ui.press", "ui.type", "ui.check"):
            require(("target" in args) != ("label" in args), "one target ID or one label")
        command = {"action": op[3:], **args}
        if op in ("ui.notificationPermission", "ui.openNotification"):
            name = runtime.installed(state)["name"]
            require(type(name) is str and 0 < len(name) <= 256 and name.isprintable(), "app display name")
            command["appName"] = name
        observe = command.pop("observe", None)
        require(observe is None or observe, "observation targets or fields")
        result = rpc(state, "ui", command=command)
        if observe:
            try:
                return {**result, "observation": post_action(state, observe)}
            except Failure as exc:
                return {**result, "observationError": exc.public(), "delivered": True}
        return result
    if op.startswith("runtime.") or op == "gatt":
        channel, action, params = (
            ("runtime", op[8:], args) if op != "gatt" else ("gatt", args["action"], args.get("params"))
        )
        return runtime.sdk(state, channel, action, params, paused=lambda: require_running(debug(state)))
    if op == "app.status":
        return runtime.process_status(state, **args)
    if op == "app.logs":
        return runtime.logs(state, **args)
    if op == "app.metrics":
        return runtime.metrics(state, **args)
    if op == "app.info":
        from .ios_device import app_info

        return app_info(state)
    if op == "app.url":
        url = args["url"]
        require(url.isprintable() and urlsplit(url).scheme not in ("", "file", "data", "javascript"), "app URL")
        sim("openurl", udid, url)
    elif op == "app.push":
        bundle = runtime.installed(state)["bundleId"]
        payload = encoded_payload(args["payload"], bundle)
        try:
            sim("push", udid, bundle, "-", stdin=payload)
        except Failure as exc:
            if exc.code != "COMMAND_FAILED":
                raise
            # Do not store simctl diagnostics that might echo notification contents.
            raise Failure(
                "PUSH_REJECTED",
                "simctl rejected the notification. Check the app installation and aps fields before retrying.",
                4,
                written="unknown",
            ) from None
        return {"ok": True, "accepted": True, "bundleId": bundle, "bytes": len(payload), "transport": "simctl"}
    elif op == "device.statusBar":
        options = [
            "override",
            "--time",
            "9:41",
            "--batteryLevel",
            "100",
            "--batteryState",
            "charged",
            "--wifiMode",
            "active",
            "--wifiBars",
            "3",
            "--cellularMode",
            "active",
            "--cellularBars",
            "4",
        ]
        sim("status_bar", udid, *(options if args["mode"] == "preview" else ["clear"]))
    elif op == "device.appearance":
        sim("ui", udid, "appearance", args["style"])
    elif op in ("device.textSize", "device.increaseContrast"):
        if op == "device.textSize":
            option, value = "content_size", args["size"]
        else:
            option, value = "increase_contrast", "enabled" if args["enabled"] else "disabled"
        sim("ui", udid, option, value)
        if sim("ui", udid, option, check=False) != value:
            raise Failure(
                "SETTING_UNCONFIRMED", "Simulator did not confirm the new UI setting.", 3, written="unknown"
            )
        return {"ok": True, **args}
    elif op == "device.biometric":
        return biometric(udid, args["action"])
    elif op == "device.privacy":
        return privacy(state, args)
    elif op == "device.location":
        if args:
            require(len(args) == 2, "latitude and longitude")
            sim("location", udid, "set", f"{args['latitude']},{args['longitude']}")
        else:
            sim("location", udid, "clear")
    elif op in ("device.route", "device.routeStop"):
        from .ios_device import route

        return route(udid, op, args)
    elif op == "screenshot":
        return screenshot(state)
    elif op == "record":
        return record(state, args["seconds"])
    else:
        raise Failure("UNSUPPORTED_OPERATION", "Unknown device operation.")
    return {"ok": True}
