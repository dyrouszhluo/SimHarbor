"""TouchRig operations bound to one Harbor instance. Native tools stay on the host."""

import os
import re
import sys
from pathlib import Path

from vendor.touchrig.apploop import inspect_app, stream_query, trace_tools, watch_store
from vendor.touchrig.apploop.session_protocol import SessionError

from . import watch_format
from .common import encode, home
from .errors import Failure, require

ENGINE = Path(__file__).resolve().parents[1] / "vendor" / "touchrig"
CLI = {
    "inspect-app": "touchrig.inspect",
    "stream": "touchrig.stream",
    "watch": "touchrig.watch",
    "timeline": "touchrig.timeline",
    "motion-check": "touchrig.motion",
}


def native(args):
    """Exec without capturing stdout. This also preserves the upstream stdio MCP protocol."""
    env = {**os.environ, "APPLOOP_HOME": str(home() / "touchrig")}
    os.execve(sys.executable, [sys.executable, "-B", str(ENGINE / "bin/apploop"), *args], env)


def register(cmd, catalog):
    cmd("touchrig", "Run the bundled TouchRig CLI locally, including its native MCP and Studio", box=False)
    for alias, name in CLI.items():
        spec = catalog[name]
        parser = cmd(alias, spec.description)
        parser.allow_abbrev = False
        for field, rule in spec.inputs["properties"].items():
            if field in ("operation", "kind"):
                parser.add_argument(field, choices=rule["enum"])
                continue
            flag = "--" + re.sub("[A-Z]", lambda m: "-" + m[0].lower(), field)
            opts = {"dest": field, "required": field in spec.inputs["required"], "help": rule.get("description")}
            if rule["type"] == "boolean":
                opts.update(action="store_true", default=None)
            elif field in ("where", "checks"):
                opts.update(metavar="JSON", help="Inline JSON, @file or - for stdin")
            elif field == "region":
                opts.update(nargs=4, type=float, metavar=("LEFT", "TOP", "WIDTH", "HEIGHT"))
            elif rule["type"] == "array":
                opts.update(nargs="+")
            else:
                opts.update(type={"integer": int, "number": float}.get(rule["type"], str))
            parser.add_argument(flag, **opts)
        if spec.writes:
            parser.add_argument("--request-id")


def arguments(args, inputs, json_input):
    params = {k: v for k, v in vars(args).items() if k in inputs["properties"] and v is not None}
    for field in ("where", "checks"):
        if field in params:
            params[field] = json_input(params[field])
    return params


def stored(name, args):
    return name in ("touchrig.motion", "touchrig.timeline") or (
        name == "touchrig.watch" and args["operation"] in watch_store.READS
    )


def validate(name, args):
    # Shared upstream validators check mutually exclusive options beyond the JSON schema.
    options = dict(args)
    try:
        if name in ("touchrig.inspect", "android.touchrig.inspect"):
            inspect_app.validate_query(options)
            if "path" in options:
                parts = options["path"].split("/")
                require(
                    not {"", ".", ".."}.intersection(parts) and "\\" not in options["path"], "app-relative path"
                )
            if "sql" in options:
                # Reject obvious writes at the boundary. Each SDK enforces read-only
                # execution itself, including WITH clauses and individual pragmas.
                require(
                    re.match(r"(?i)^\s*(?:select|with|values|explain|pragma)\b", options["sql"]),
                    "read-only SQL",
                )
        elif name == "touchrig.stream":
            stream_query.validate_query(options)
        elif name == "touchrig.watch":
            watch_format.pop_region(options, options.get("operation"))
            watch_store.validate_query(options)
        elif name == "touchrig.timeline":
            trace_tools.options(options)
        elif name == "touchrig.motion":
            from vendor.touchrig.apploop.extension_api import Fault
            from vendor.touchrig.apploop.motion_checks import _check_spec

            checks = args["checks"]
            require(len(encode(checks).encode()) <= 32768, "motion checks (32 KiB)")
            try:
                for index, check in enumerate(checks, 1):
                    _check_spec(check, f"checks[{index}]")
            except Fault as exc:
                raise Failure(exc.code, str(exc), exc.exit_code) from None
            require(len({check["id"] for check in checks}) == len(checks), "distinct check ids")
    except SessionError as exc:
        raise Failure("INVALID_ARGUMENT", str(exc)) from None


def availability(state):
    from . import ios_touchrig

    active = ios_touchrig.availability(state)
    active["touchrig.motion"] = active.get("touchrig.watch", False)
    return active


def invoke(state, name, args):
    from . import ios_touchrig, ios_watch

    if name != "touchrig.motion":
        return ios_touchrig.invoke(state, name, args)

    from vendor.touchrig.apploop import motion, motion_checks

    # Finish collection through the same worker before opening the private recording.
    ios_touchrig.invoke(state, "touchrig.watch", {"operation": "list"})
    recording = args["recordingId"]
    try:
        data, _ = watch_store._read(ios_touchrig.recording_dir(state), recording)
        result = motion_checks._result({"checks": args["checks"]}, ios_watch.load(data), recording)
    except SessionError as exc:
        raise Failure(exc.code, str(exc), exc.exit_code) from None
    except motion.MotionError as exc:
        raise Failure("MOTION_RECORDING_INVALID", str(exc), 3) from None
    return result
