"""Local, app-scoped simulator controls. Never accept a host command or arbitrary domain."""

import re

from . import devices, runtime
from .common import locked, parse_json, sim
from .errors import Failure, require
from .session import idle


def notify(udid, bundle, action, key, value):
    """Only a suffix is accepted. The caller cannot post to a system service."""
    name = f"{bundle}.{key}"
    require(len(name) <= 255, "notification name (bundle plus suffix up to 255 characters)")
    require(
        action in ("set", "post", "get") and (action == "set") == (value is not None), "notify action and value"
    )
    args = ("spawn", udid, "notifyutil")
    if action == "post":
        sim(*args, "-p", name)
        return {"name": name, "posted": True}
    if action == "set":
        require(re.fullmatch(r"[0-9]{1,20}", value) and int(value) < 2**64, "unsigned 64-bit state")
        sim(*args, "-s", name, value)
    result = sim(*args, "-g", name)
    key_read, _, digits = result.rpartition(" ")
    if key_read != name or not digits.isdecimal() or (action == "set" and int(digits) != int(value)):
        raise Failure(
            "NOTIFY_UNCONFIRMED",
            "Cannot confirm Darwin state. Register the name in the app before setting it.",
            3,
            written="unknown" if action == "set" else "none",
        )
    return {"name": name, "state": int(digits)}


def defaults(udid, bundle, action, key, value):
    require(
        action in ("read", "write", "delete") and (action == "write") == (value is not None),
        "defaults action and value",
    )
    command = ("spawn", udid, "defaults", action, bundle, key)
    if action == "read":
        return {"bundleId": bundle, "key": key, "text": sim(*command)}
    if action == "write":
        item = parse_json(value)
        if type(item) is bool:
            params = ("-bool", "YES" if item else "NO")
        elif type(item) is int:
            require(-(2**31) <= item < 2**31, "32-bit integer")
            params = ("-int", str(item))
        else:
            require(
                type(item) is str and len(item) <= 1024 and "\0" not in item, "JSON string, integer or boolean"
            )
            params = ("-string", item)
        sim(*command, *params)
    else:
        sim(*command)
    return {"bundleId": bundle, "key": key, "action": action, "nextOperation": "app.launch"}


def local(session, args):
    with locked(session.name):
        state = session.state()
        if state.get("task"):
            raise Failure("TASK_ACTIVE", "Use a separate development simulator outside the frozen task.", 3)
        if devices.verify(state) != "Booted":
            raise Failure("NOT_BOOTED", "Boot the simulator first.", 3)
        idle(state)
        udid = state["udid"]
        if args.cmd == "clipboard":
            require(0 < len(args.text) <= 4096 and "\0" not in args.text, "clipboard text (1–4096 characters)")
            sim("pbcopy", udid, stdin=args.text.encode())
            return {"copied": True, "characters": len(args.text)}
        bundle = runtime.installed(state)["bundleId"]
        require(
            re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)+", bundle)
            and not (bundle.lower() + ".").startswith(("com.apple.", "apple.", "system.", "user.")),
            "non-system application bundle",
        )
        require(
            re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*(?:\.[a-zA-Z0-9_-]+)*", args.key) and len(args.key) <= 128,
            "app key",
        )
        if args.cmd == "notify":
            return notify(udid, bundle, args.action, args.key, args.value)
        require(args.cmd == "defaults", "local device command")
        if args.action != "read" and runtime.process_status(state, waitMs=0)["state"] == "running":
            raise Failure("APP_RUNNING", "Call app.terminate before changing user defaults.", 3)
        return defaults(udid, bundle, args.action, args.key, args.value)
