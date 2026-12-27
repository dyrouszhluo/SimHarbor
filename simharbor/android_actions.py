"""Bound app and emulator operations. No general adb, intent or file interface."""

import re
import shlex
from urllib.parse import urlsplit

from .common import write_json
from .contract import OPS, schema, string, validate
from .errors import Failure, require

PERMISSIONS = {
    "camera": "CAMERA",
    "microphone": "RECORD_AUDIO",
    "notifications": "POST_NOTIFICATIONS",
    "photos": "READ_MEDIA_IMAGES",
    "videos": "READ_MEDIA_VIDEO",
    "coarse-location": "ACCESS_COARSE_LOCATION",
    "fine-location": "ACCESS_FINE_LOCATION",
}
KEYS = ("back", "enter", "tab", "escape", "del", "dpad_up", "dpad_down", "dpad_left", "dpad_right", "dpad_center")
NETWORK = ("status", "full", "edge", "umts", "lte")
INPUTS = {
    "app_status": schema({}),
    "perf": schema({}),
    "terminate": OPS["app.terminate"].inputs,
    "open_url": OPS["app.url"].inputs,
    "key": schema({"key": string(*KEYS)}, ["key"]),
    "location": {**OPS["device.location"].inputs, "required": ["latitude", "longitude"]},
    "appearance": OPS["device.appearance"].inputs,
    "network": schema({"profile": string(*NETWORK)}, ["profile"]),
}
FLOW_ACTIONS = {
    "app.terminate": "terminate",
    "app.url": "open_url",
    "device.location": "location",
    "device.appearance": "appearance",
}


def register(actions):
    options = actions.add_parser(
        "perf", help="Sample main process CPU, memory and UI jank"
    ).add_mutually_exclusive_group()
    options.add_argument("--memory", action="store_true", help="Read memory, heap and frame counters without top")
    options.add_argument("--seconds", type=int, help="Capture at up to 1 Hz for 1–600 seconds")
    options.add_argument("--since", type=int, metavar="SECONDS", help="Summarize the tail of the last capture")
    group = actions.add_parser(
        "battery", help="Simulate an unplugged battery or restore live readings"
    ).add_subparsers(dest="mode", required=True)
    group.add_parser("set").add_argument("level", type=int)
    group.add_parser("status")
    group.add_parser("reset")
    group = actions.add_parser(
        "file", help="Transfer a file in the bound debug app's files directory"
    ).add_subparsers(dest="mode", required=True)
    p = group.add_parser("put")
    p.add_argument("source")
    p.add_argument("--name", required=True)
    p = group.add_parser("get")
    p.add_argument("name")
    p.add_argument("--out", required=True)
    actions.add_parser("app-status", help="Inspect installation, process memory and declared runtime permissions")
    actions.add_parser("terminate", help="Stop the bound app without erasing its data")
    actions.add_parser("open-url", help="Open a deep link only in the bound app").add_argument("url")
    actions.add_parser("key", help="Press a navigation key").add_argument("key", choices=KEYS)
    p = actions.add_parser("location", help="Send one GPS fix in decimal degrees")
    p.add_argument("--latitude", type=float, required=True)
    p.add_argument("--longitude", type=float, required=True)
    actions.add_parser("appearance", help="Change Android night mode").add_argument(
        "style", choices=("light", "dark")
    )
    actions.add_parser("network", help="Inspect or set emulator speed and latency").add_argument(
        "profile", choices=NETWORK, nargs="?", default="status"
    )
    p = actions.add_parser("permission", help="Set a declared runtime permission on the bound package")
    p.add_argument("action", choices=("grant", "revoke"))
    p.add_argument("service", choices=PERMISSIONS)
    group = actions.add_parser(
        "tunnel", help="Map a device TCP port to a local development server"
    ).add_subparsers(dest="mode", required=True)
    group.add_parser("list")
    p = group.add_parser("add")
    p.add_argument("host_port", type=int)
    p.add_argument("--device-port", type=int)
    group.add_parser("remove").add_argument("device_port", type=int)


def app_status(device):
    package = device.state["package"]
    packages = device.command("shell", "pm", "list", "packages", "--user", "0", package)
    installed = "package:" + package in packages.splitlines()
    result = {"package": package, "installed": installed, "running": False, "processes": [], "permissions": {}}
    if not installed:
        return result
    processes = device.command("shell", "ps", "-A", "-o", "PID,RSS,NAME").splitlines()
    require(processes and processes[0].split() == ["PID", "RSS", "NAME"], "Android process table")
    for row in processes[1:]:
        fields = row.split()
        if len(fields) == 3 and (fields[2] == package or fields[2].startswith(package + ":")):
            pid, rss, _ = fields
            require(pid.isdecimal() and rss.isdecimal(), "process counters")
            result["processes"].append({"pid": int(pid), "rssKiB": int(rss)})
    result["running"] = bool(result["processes"])
    details = device.command("shell", "dumpsys", "package", package)
    for service, permission in PERMISSIONS.items():
        match = re.search(r"^\s*android\.permission\." + permission + r": granted=(true|false)\b", details, re.M)
        if match:
            result["permissions"][service] = match[1] == "true"
    return result


def permission(device, action, service):
    require(service in PERMISSIONS and action in ("grant", "revoke"), "runtime permission")
    before = app_status(device)
    if service not in before["permissions"]:
        raise Failure("PERMISSION_UNAVAILABLE", "No matching runtime permission. Check app-status.", 3)
    granted = action == "grant"
    if before["permissions"][service] != granted:
        device.command(
            "shell",
            "pm",
            action,
            "--user",
            "0",
            device.state["package"],
            "android.permission." + PERMISSIONS[service],
        )
    after = app_status(device)
    if after["permissions"].get(service) is not granted:
        raise Failure("PERMISSION_UNCONFIRMED", "Recheck app-status before retrying.", 3)
    return {"service": service, "granted": granted, "running": after["running"]}


def validate_action(op, args):
    validate(args, INPUTS[op])
    if op == "open_url":
        url = args["url"]
        require(re.fullmatch(r"[A-Za-z][A-Za-z0-9+.\-]*://[A-Za-z0-9._~:/?\[\]#%&=+,-]+", url), "deep link")
        try:
            parts = urlsplit(url)
            require(
                parts.hostname
                and parts.scheme not in ("file", "intent", "content", "data", "javascript", "android-app"),
                "app link scheme and host",
            )
        except ValueError:
            raise Failure("INVALID_ARGUMENT", "Invalid app link.") from None


def emu(device, *args):
    out = device.command("emu", *args)
    if not out or out.splitlines()[-1] != "OK":
        raise Failure(
            "EMULATOR_UNCONFIRMED", "Emulator did not confirm the command. Inspect state before retrying.", 3
        )
    return out.splitlines()[:-1]


def execute(device, op, args):
    from .android import foreground

    validate_action(op, args)
    package = device.state["package"]
    if op == "perf":
        return perf(device)
    if op == "app_status":
        return app_status(device)
    if op == "terminate":
        if not app_status(device)["installed"]:
            raise Failure("APP_NOT_INSTALLED", "Install the bound app first.", 3)
        if device.state.get("touchrig") is True:
            from .android_touchrig import disconnect

            disconnect(device)
        device.command("shell", "am", "force-stop", "--user", "0", package)
        if app_status(device)["running"]:
            raise Failure("STOP_FAILED", "The bound application is still running.", 3)
        return {"package": package, "terminated": True}
    if op == "open_url":
        intent = ["-a", "android.intent.action.VIEW", "-d", shlex.quote(args["url"]), "-p", package]
        resolved = device.command("shell", "cmd", "package", "resolve-activity", "--brief", *intent)
        if not resolved or not resolved.splitlines()[-1].startswith(package + "/"):
            raise Failure("LINK_UNHANDLED", "No activity in the bound package handles this link.", 3)
        out = device.command("shell", "am", "start", "-W", *intent)
        if "Status: ok" not in out.splitlines() or foreground(device) != package:
            raise Failure("LINK_UNCONFIRMED", "Check the app before retrying the link.", 3)
        return {"package": package, "opened": True}
    if op == "key":
        foreground(device)
        device.command("shell", "input", "keyevent", "KEYCODE_" + args["key"].upper())
        return {"sent": True}
    if op == "location":
        emu(device, "geo", "fix", f"{args['longitude']:.7f}", f"{args['latitude']:.7f}")
        return {"sent": True}
    if op == "appearance":
        night = "yes" if args["style"] == "dark" else "no"
        device.command("shell", "cmd", "uimode", "night", night)
        if "Night mode: " + night not in device.command("shell", "cmd", "uimode", "night"):
            raise Failure("STYLE_UNCONFIRMED", "Android did not confirm the requested style.", 3)
        return {"style": args["style"]}
    profile = args["profile"]
    if profile != "status":
        emu(device, "network", "speed", profile)
        emu(device, "network", "delay", "none" if profile == "full" else profile)
    values = {}
    for row in emu(device, "network", "status"):
        match = re.fullmatch(
            r"\s*(download speed|upload speed|minimum latency|maximum latency):\s*(\d+) (?:bits/s|ms).*", row
        )
        if match:
            key = {
                "download speed": "downBps",
                "upload speed": "upBps",
                "minimum latency": "minDelayMs",
                "maximum latency": "maxDelayMs",
            }[match[1]]
            values[key] = int(match[2])
    if len(values) != 4:
        raise Failure("NETWORK_UNCONFIRMED", "Could not read all network settings.", 3)
    return values


def tunnel(device, mode, device_port=None, host_port=None):
    """A CLI-only reverse mapping. Refuse to overwrite or remove a foreign rule."""
    require(mode in ("add", "list", "remove"), "tunnel operation")
    if device_port is None:
        device_port = host_port
    for port in (device_port, host_port):
        if port is not None:
            require(
                type(port) is int
                and 1024 <= port <= 65535
                and port not in (5037, device.state["serverPort"])
                and not 5554 <= port <= 5681,
                "unprivileged development port",
            )
    owned = device.state.setdefault("tunnels", {})

    def mappings():
        rows = device.command("reverse", "--list").splitlines()
        return {int(a): int(b) for row in rows for a, b in re.findall(r"(?:^| )tcp:(\d+) tcp:(\d+)$", row)}

    live = mappings()
    if mode == "list":
        return {
            "tunnels": [
                {"devicePort": port, "hostPort": host}
                for port, host in live.items()
                if owned.get(str(port)) == host
            ]
        }
    local = f"tcp:{device_port}"
    if mode == "add":
        if device_port in live:
            raise Failure("PORT_BUSY", "The emulator port is already mapped.", 3)
        device.command("reverse", "--no-rebind", local, f"tcp:{host_port}")
        if mappings().get(device_port) != host_port:
            raise Failure("TUNNEL_UNCONFIRMED", "Cannot verify reverse mapping. Stop the AVD if needed.", 3)
        owned[str(device_port)] = host_port
    else:
        if device_port not in live or live[device_port] != owned.get(str(device_port)):
            raise Failure("UNOWNED_TUNNEL", "No matching managed mapping. Nothing removed.", 3)
        device.command("reverse", "--remove", local)
        if device_port in mappings():
            raise Failure("TUNNEL_UNCONFIRMED", "Mapping still active.", 3)
        del owned[str(device_port)]
    write_json(device.file, device.state)
    return {"devicePort": device_port, "hostPort": host_port, "active": mode == "add"}


def perf(device, *, memory_only=False, history=False):
    package = device.state["package"]
    pid = device.command("shell", "pidof", "-s", package, check=False)
    if not pid or not re.fullmatch("[1-9][0-9]{0,8}", pid):
        raise Failure("APP_NOT_RUNNING", "Launch the main app process before sampling.", 3)
    if not memory_only:
        cpu = device.command(
            "shell", "top", "-b", "-n", "2", "-d", "0.5" if history else "1", "-p", pid, "-o", "PID,%CPU,RSS,NAME"
        )
        samples = re.findall(
            r"^\s*" + pid + r"\s+(\d+(?:\.\d+)?)\s+\d+\s+" + re.escape(package) + r"\s*$", cpu, re.M
        )
    memory = device.command("shell", "dumpsys", "meminfo", pid)
    totals = re.search(r"TOTAL PSS:\s*(\d+)\s+TOTAL RSS:\s*(\d+)", memory)
    frames = device.command("shell", "dumpsys", "gfxinfo", pid)
    if device.command("shell", "pidof", "-s", package, check=False) != pid:
        raise Failure("PROCESS_CHANGED", "The main app process changed during sampling.", 3)
    if not totals or (not memory_only and len(samples) < 2):
        raise Failure("PERF_UNAVAILABLE", "No stable CPU and memory sample.", 3)
    result = {
        "pid": int(pid),
        "cpuPercent": None if memory_only else float(samples[-1]),
        "pssKiB": int(totals[1]),
        "rssKiB": int(totals[2]),
        "frames": None,
    }
    if memory_only or history:
        # The API 35 meminfo table ends in Heap Size, Heap Alloc and Heap Free.
        result["heapKiB"] = {
            name: {"size": int(size), "allocated": int(used), "free": int(free)}
            for name, size, used, free in re.findall(
                r"^\s*(Native|Dalvik) Heap[ \t]+(?:\d+[ \t]+){4,8}(\d+)[ \t]+(\d+)[ \t]+(\d+)[ \t]*$",
                memory,
                re.M,
            )
        }
    count = re.search(r"Total frames rendered: (\d+)", frames)
    janky = re.search(r"Janky frames: (\d+)", frames)
    if count and janky and int(count[1]) > 0:
        result["frames"] = {
            "rendered": int(count[1]),
            "janky": int(janky[1]),
            "percentileMs": {k: int(v) for k, v in re.findall(r"(\d+)th percentile: (\d+)ms", frames)},
        }
    return result


def battery(device, mode, level=None):
    require(mode in ("status", "reset", "set"), "battery mode")
    if mode == "set":
        require(type(level) is int and 0 <= level <= 100, "battery level")
        device.command("shell", "cmd", "battery", "unplug")
        device.command("shell", "cmd", "battery", "set", "level", level)
    elif mode == "reset":
        device.command("shell", "cmd", "battery", "reset")
    text = device.command("shell", "dumpsys", "battery")
    current = re.search(r"^\s*level: (\d+)\s*$", text, re.M)
    simulated = "UPDATES STOPPED" in text
    if (
        not current
        or (mode == "set" and (not simulated or int(current[1]) != level))
        or (mode == "reset" and simulated)
    ):
        raise Failure("BATTERY_UNCONFIRMED", "Check battery status before retrying.", 3)
    return {"level": int(current[1]), "simulated": simulated}
