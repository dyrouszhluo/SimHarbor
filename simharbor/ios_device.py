"""Small simulator helpers with no caller-selected bundle, path or executable."""

import plistlib

from . import runtime
from .common import parse_json, run, sim
from .errors import Failure, require


def route_args(args):
    if args.stop:
        require(args.speed is None and args.interval is None, "--stop without --speed or --interval")
        return "device.routeStop", {}
    params = {"waypoints": [{"latitude": lat, "longitude": lon} for lat, lon in args.point]}
    for key in ("speed", "interval"):
        if getattr(args, key) is not None:
            params[key] = getattr(args, key)
    return "device.route", params


def route(udid, operation, args):
    if operation == "device.routeStop":
        sim("location", udid, "clear")
        return {"cleared": True}
    speed, interval = args.get("speed", 20), args.get("interval", 1)
    points = args["waypoints"]
    data = "".join(f"{p['latitude']:.8f},{p['longitude']:.8f}\n" for p in points)
    try:
        # Keep the route out of process listings and the operation receipt.
        sim("location", udid, "start", f"--speed={speed}", f"--interval={interval}", "-", stdin=data.encode())
    except Failure as exc:
        if exc.code != "COMMAND_FAILED":
            raise
        raise Failure(
            "ROUTE_UNCONFIRMED",
            "Check the waypoints and simulator location support. Clear the route before retrying.",
            3,
            written="unknown",
        ) from None
    return {"accepted": True, "points": len(points), "speed": speed, "interval": interval}


def app_info(state):
    bundle = runtime.installed(state)["bundleId"]
    raw = sim("appinfo", state["udid"], bundle, check=False, binary=True)
    if not raw:
        raise Failure("APP_INFO_UNAVAILABLE", "Check that the bound build is still installed.", 3)
    # simctl returns a property list which can contain full local paths and entitlements.
    text = run(["/usr/bin/plutil", "-convert", "json", "-o", "-", "-"], stdin=raw, check=False)
    if not text:
        raise Failure("APP_INFO_UNAVAILABLE", "Could not read the simulator's app metadata.", 3)
    info = parse_json(text)
    if type(info) is not dict or info.get("CFBundleIdentifier") != bundle:
        raise Failure("BUNDLE_MISMATCH", "The simulator did not confirm the installed bundle.", 3)
    # Newer simctl builds omit version numbers. Read the installed bundle,
    # never one of the raw paths returned by appinfo.
    path = runtime.container(state) / "Info.plist"
    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 2**20, "installed Info.plist")
    try:
        metadata = plistlib.loads(path.read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        raise Failure("APP_INFO_UNAVAILABLE", "Could not read installed Info.plist.", 3) from None
    if type(metadata) is not dict or metadata.get("CFBundleIdentifier") != bundle:
        raise Failure("BUNDLE_MISMATCH", "The installed app metadata changed. Reinstall the build.", 3)
    result = {"bundleId": bundle}
    for key, name in (
        ("CFBundleDisplayName", "name"),
        ("CFBundleShortVersionString", "version"),
        ("CFBundleVersion", "build"),
        ("ApplicationType", "type"),
    ):
        value = info.get(key) or metadata.get(key)
        if type(value) is str and value.isprintable() and 0 < len(value) <= 128:
            result[name] = value
    return result
