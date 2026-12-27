"""Local host CLI. Use 'call' for the same v1 operations as MCP and HTTP."""

import argparse
import json
import sys
from pathlib import Path

from . import __version__, devices, host, learning, rig
from .common import encode, home, parse_json
from .contract import OPS
from .errors import Failure, require
from .session import Session, manage, provision
from .workspace import configure, workspace

OPERATIONS = {
    "boot": "boot",
    "build": "build",
    "test": "test",
    "run": "run",
    "status": "status",
    "describe": "describe",
    "events": "events",
    "logs": "app.logs",
    "appinfo": "app.info",
    "tree": "ui.tree",
    "tap": "ui.tap",
    "screenshot": "screenshot",
    "record": "record",
    "debug": "debug",
    "context": "agent.context",
    "diff": "agent.diff",
    "verify": "agent.verify",
}


def parser():
    root = argparse.ArgumentParser(
        prog="harbor",
        description="SimHarbor · Mobile Agent Sandbox Harness",
        epilog="See README.md for exercises, LLDB and the Docker gateway.",
    )
    root.add_argument("--version", action="version", version=__version__)
    root.add_argument("--pretty", action="store_true", help="indent JSON results")
    commands = root.add_subparsers(dest="cmd", required=True)
    from . import android, harmony, ios_files, motion_compare, motion_fit, motion_sync, scan, trio, workspace_cli

    android.register(commands)
    harmony.register(commands)
    ios_files.register(commands)
    scan.register(commands)
    trio.register(commands)
    workspace_cli.register(commands)
    commands.add_parser("cloud", help="Remote Workspaces, job scheduling and local Docker workers")

    def cmd(name, help_text, *, box=True):
        p = commands.add_parser(name, help=help_text, description=help_text)
        if box:
            p.add_argument("name", help="sandbox name")
        return p

    rig.register(cmd, OPS)
    motion_compare.register(cmd)
    motion_fit.register(cmd)
    motion_sync.register(cmd)
    cmd("doctor", "Check the Mac toolchain", box=False)
    p = cmd("check-video", "Independently decode a short H.264 MP4 using local ffmpeg and ffprobe", box=False)
    p.add_argument("file")
    p.add_argument("--duration", type=float, help="expected seconds")
    p.add_argument("--tolerance", type=float, default=0.1, help="allowed timing error in seconds")
    p.add_argument("--ratio", help="output width:height, e.g. 1:1")
    p.add_argument("--mono", action="store_true", help="require grayscale frames")
    p.add_argument("--color", action="store_true", help="require colour in the movie")
    p.add_argument("--silent", action="store_true", help="require no audio track")
    p.add_argument("--audio", action="store_true", help="require audible aligned AAC")
    p.add_argument("--motion", action="store_true", help="require moving frames")
    p.add_argument("--reference", help="source to compare against the centred crop and retiming")
    p.add_argument("--speed", type=float, default=1)
    p.add_argument("--start", type=float, default=0, help="trim start in the reference")
    cmd("devices", "List installed iOS runtimes and valid device types", box=False)
    cmd("ls", "List managed sandboxes", box=False)
    cmd("schema", "Print the versioned operation contract", box=False)
    p = cmd("new", "Scaffold a SwiftUI app with Xcode, Bazel and TouchRig", box=False)
    p.add_argument("directory")
    p.add_argument("--name", help="application target, defaults to the directory name")
    p.add_argument("--bundle", help="reverse DNS bundle ID")
    p.add_argument(
        "--template",
        choices=("blank", "counter"),
        default="counter",
        help="use blank to start from a minimal SwiftUI shell",
    )
    p.add_argument("--title", help="display name on the home screen")
    p.add_argument("--resource", action="append", default=[], help="bundle local test media (repeatable)")
    cmd("recover", "Close an interrupted verification as blocked. Does not replay actions.")
    cmd("path", "Show the sandbox directories on this Mac")

    def source(p):
        p.add_argument("--project", "-p", help="project directory, .xcodeproj or .xcworkspace")
        p.add_argument("--app", help="prebuilt Simulator .app, .zip or .ipa")
        p.add_argument("--profile", help="named simharbor.json profile")
        p.add_argument("--scheme")
        p.add_argument("--bazel", help="Bazel application label, e.g. //App:App")
        p.add_argument("--touchrig", choices=("runtime", "gatt"), action="append", help="enable a Debug bridge")

    def model(p):
        p.add_argument("--device", help="model name from 'devices'")
        p.add_argument("--runtime", help="installed iOS version")

    for name, text in (
        ("demo", "Boot, build and launch the Beacon example"),
        ("up", "Create a simulator and bind an optional project"),
    ):
        p = cmd(name, text, box=name != "demo")
        if name == "demo":
            p.add_argument("name", nargs="?", default="demo")
            p.add_argument("--profile", choices=("xcode", "bazel"), default="xcode")
        else:
            source(p)
            p.add_argument("--run", action="store_true", help="build, install and launch")
            p.add_argument("--reuse", action="store_true", help="reuse only an identical configuration")
        model(p)
        p.add_argument("--mode", choices=("mirror", "copy", "live"), default="mirror")
    p = cmd("media", "Import local photos, movies or test vCards into this simulator library")
    p.add_argument("files", nargs="+")
    p = cmd("push", "Simulate a notification for the installed app with local simctl, without contacting APNs")
    source_args = p.add_mutually_exclusive_group(required=True)
    source_args.add_argument("--file", metavar="PATH", help="raw .apns or JSON fixture, or - for stdin")
    source_args.add_argument("--json", metavar="JSON", help="inline APNs object with an aps key")
    source_args.add_argument("--alert", metavar="BODY", help="build a simple alert from its text")
    p.add_argument("--title", help="optional title for --alert")
    p.add_argument("--request-id", help="stable key for one simulated notification")
    p = cmd("route", "Simulate waypoints on this iOS device or clear the simulated location")
    route = p.add_mutually_exclusive_group(required=True)
    route.add_argument(
        "--point", nargs=2, action="append", type=float, metavar=("LAT", "LON"), help="repeat 2–100 times"
    )
    route.add_argument("--stop", action="store_true", help="stop any route and clear the location override")
    p.add_argument("--speed", type=float, help="meters per second (default 20)")
    p.add_argument("--interval", type=float, help="seconds per update (default 1)")
    p.add_argument("--request-id", help="stable receipt key for one route action")
    p = cmd("notify", "Post or get/set a Darwin notification under the installed app's bundle ID")
    p.add_argument("action", choices=("post", "get", "set"))
    p.add_argument("key", help="name suffix, for example demo.event")
    p.add_argument("value", nargs="?", help="unsigned integer, only for set")
    p = cmd("defaults", "Access one installed app preference in a development simulator")
    p.add_argument("action", choices=("read", "write", "delete"))
    p.add_argument("key")
    p.add_argument("value", nargs="?", help="JSON string, integer or boolean, only for write")
    p = cmd("clipboard", "Write text to the simulator pasteboard. Disable automatic pasteboard sync first.")
    p.add_argument("--text", required=True)
    p = cmd("profile", "Capture private diagnostics for a running development simulator app")
    p.add_argument("--seconds", type=int, default=5, help="sampling window, 1–60 seconds (default 5)")
    p.add_argument(
        "--include",
        default="perf",
        help="comma-separated perf,stacks,logs,memory,heap,lsof,leaks or all (default perf)",
    )
    cmd("list-apps", "List user-installed apps on this managed simulator")
    p = cmd("uninstall", "Delete the bound app and its local data from this development simulator")
    p.allow_abbrev = False
    p.add_argument("--confirm-bundle", required=True, help="exact installed bundle ID")
    p = cmd("reset-keychain", "Erase the entire managed development simulator's keychain for all apps")
    p.allow_abbrev = False
    p.add_argument("--confirm-udid", required=True, help="exact simulator UDID from harbor status")
    p = cmd("install", "Stage and install a simulator package")
    p.add_argument("package")
    p = cmd("launch", "Launch the installed app with optional arguments or environment")
    p.add_argument("--env", action="append", default=[], metavar="NAME=VALUE")
    p.add_argument(
        "--arg", action="append", default=[], help="repeatable, use --arg=-flag for dash-prefixed values"
    )
    p.add_argument("--wait-for-debugger", action="store_true")
    cmd("stop", "Stop the debugger, test bridge and simulator")
    cmd("reset", "Erase this simulator's data and boot it again")
    cmd("rm", "Delete only the managed device and its instance files").add_argument(
        "--discard", action="store_true", help="also discard a private source copy"
    )
    p = cmd("fork", "Clone a stopped simulator and branch its current sources")
    p.add_argument("destination")
    p.add_argument("--boot", action="store_true")

    def key(p):
        p.add_argument("--request-id", help="unique stable receipt key for one mutation")

    for alias, operation in OPERATIONS.items():
        p = cmd(alias, OPS[operation].description)
        if OPS[operation].writes:
            key(p)
        if alias == "describe":
            p.add_argument("--schemas", action="store_true")
        if alias in ("tree", "events"):
            p.add_argument("--limit", type=int)
        if alias == "events":
            p.add_argument("--after", type=int)
        if alias == "logs":
            p.add_argument("--seconds", type=int)
            p.add_argument("--lines", type=int)
        if alias == "tree":
            p.add_argument("--compact", action="store_true")
            p.add_argument("--filter")
        if alias == "tap":
            p.add_argument("target")
        if alias == "record":
            p.add_argument("seconds", type=int)
        if alias == "debug":
            p.add_argument("action", choices=OPS["debug"].inputs["properties"]["action"]["enum"])
            p.add_argument("params", nargs="?", default="{}", help="JSON parameters or @file")
    p = cmd(
        "codex", "Use the optional headless Astra CLI to request one iOS build, run, launch, test or verification"
    )
    p.add_argument("instruction", help="plain instruction, or - for stdin")
    key(p)
    p = cmd("call", "Invoke any scoped v1 operation with JSON, @file, or - for stdin")
    p.add_argument("op")
    p.add_argument("args", nargs="?", default="{}")
    key(p)
    p = cmd("inspect", "Run a local LLDB inspection on an existing paused debug session")
    from .touchrig.debugger import LOCAL_COMMANDS

    p.add_argument("--stop-id", required=True, help="stopId from debug status")
    selection = p.add_mutually_exclusive_group(required=True)
    selection.add_argument("--command", choices=sorted(LOCAL_COMMANDS))
    selection.add_argument("--expr", help="trusted local expression evaluated in the paused process")
    p = cmd("lldb", "Run local native LLDB on the verified process. Pass extra flags after --")
    p.add_argument("--dsym", help="optional matching .dSYM")

    def driver_flags(p):
        p.add_argument("--docker", action="store_true", help="run a JSONL driver in a restricted container")
        p.add_argument("--image", help="prebuilt local Docker driver image with a JSONL entrypoint")
        p.add_argument("--steps", type=int, default=30)
        p.add_argument("--timeout", type=int, default=120, help="seconds per driver decision")

    for action, purpose in (
        ("task", "Freeze acceptance tests and allowed files for an agent"),
        ("exercise", "Create a fresh example with a reproducible persistence defect"),
        (
            "matrix",
            "Verify one snapshot across devices. Add -- COMMAND or --docker --image IMAGE to code on failed cases.",
        ),
    ):
        p = cmd(action, purpose, box=action != "matrix")
        p.add_argument("--experiment", default="default")
        p.add_argument("--no-recall", action="store_true")
        if action == "task":
            p.add_argument("--review", action="append", default=[], help="attach a frozen annotation by ID")
        if action == "exercise":
            p.add_argument("--profile", choices=("xcode", "bazel"), default="xcode")
            model(p)
        else:
            p.add_argument("file", help="task JSON path")
        if action == "matrix":
            source(p)
            p.add_argument("--device", action="append", help="repeat for each requested device")
            p.add_argument("--runtime")
            p.add_argument("--jobs", type=int, default=1)
            driver_flags(p)
    p = cmd("loop", "Exchange JSON lines with a coding agent command after --")
    p.add_argument("--example", action="store_true", help="use the deterministic exercise driver")
    driver_flags(p)
    p = cmd("pull", "Copy a file from the installed app's Documents folder")
    p.add_argument("--file", required=True, help="flat document filename")
    p.add_argument("-o", "--output", required=True)
    p = cmd("deliver", "Copy the verified project to a new folder")
    p.add_argument("-o", "--output", required=True)
    p = cmd("export", "Export a verified patch to a new file")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--allow-unverified", action="store_true")
    p = cmd("score", "Compare experiments on matching tasks", box=False)
    p.add_argument("name", nargs="?", help="limit results to this instance's task and project")
    p.add_argument(
        "--cohorts",
        action="store_true",
        help="separate baseline source, device, runtime, profile and recall setting",
    )
    for action in ("serve", "mcp", "connect"):
        p = cmd(
            action,
            {
                "serve": "Serve a loopback console and v1 API",
                "mcp": "Serve MCP over standard I/O",
                "connect": "Print a ready-to-use MCP server configuration",
            }[action],
        )
        scopes = p.add_mutually_exclusive_group()
        scopes.add_argument("--edit", action="store_true", help="allow editing assigned files in a copy")
        scopes.add_argument("--device-only", action="store_true", help="omit build, debug and task scopes")
        pairing = p.add_mutually_exclusive_group()
        pairing.add_argument("--android", action="store_true", help="pair this host's managed Android device")
        pairing.add_argument("--android-home", help="pair an Android device using a separate SimHarbor home")
        if action == "serve":
            p.add_argument("--port", type=int, default=7411)
            p.add_argument("--harmony-target", help="pair Animation Watch with one HDC target or @managed")
            p.add_argument("--harmony-bundle", help="pin the HarmonyOS Debug app for Animation Watch")
            p.add_argument(
                "--codex-cli",
                action="store_true",
                help="enable opt-in natural language build commands via codex exec",
            )
            p.add_argument("--movie", help="allow playback of this fixed app-exported MP4 filename")
            p.add_argument("--docker", action="store_true")
        else:
            p.add_argument("--identity", help="reject a replacement sandbox even on reconnection")
            p.add_argument("--task-id", help="reject a different task on reconnection")
            p.add_argument("--android-binding", help="reject a different Android registration on reconnection")
    p = cmd("client", "Call a running gateway using SIMHARBOR_URL and SIMHARBOR_TOKEN", box=False)
    p.add_argument("--url-file", help="private file containing the local console link")
    p.add_argument("op")
    p.add_argument("args", nargs="?", default="{}")
    key(p)
    p = cmd("client-mcp", "Expose the existing native or Docker gateway as a stdio MCP server", box=False)
    p.add_argument("--url-file", help="private file containing the local console link")
    return root


def json_input(value):
    if value == "-":
        value = sys.stdin.buffer.read()
    elif value.startswith("@"):
        value = Path(value[1:]).expanduser().read_bytes()
    return parse_json(value)


def read_config(args, mode):
    return configure(
        args.project,
        profile=args.profile,
        scheme=args.scheme,
        target=args.bazel,
        mode=mode,
        app=args.app,
        touchrig=args.touchrig,
    )


def operation(args):
    if args.cmd in rig.CLI:
        op = rig.CLI[args.cmd]
        return op, rig.arguments(args, OPS[op].inputs, json_input)
    if args.cmd == "call":
        return args.op, json_input(args.args)
    op = OPERATIONS[args.cmd]
    if op == "debug":
        return op, {"action": args.action, "params": json_input(args.params)}
    return op, {k: v for k, v in vars(args).items() if k in OPS[op].inputs["properties"] and v is not None}


def handle(args, remainder):
    command = args.cmd
    if command == "motion-sync":
        from . import motion_sync

        return motion_sync.handle(args)
    if command in ("motion-fit", "motion-verify"):
        from . import motion_fit

        return motion_fit.handle(args)
    if command in ("motion-compare", "motion-export"):
        from . import motion_compare

        return motion_compare.compare(args) if command == "motion-compare" else motion_compare.export(args)
    if command == "workspace":
        from .workspace_cli import handle as workspace_handle

        return workspace_handle(args, remainder)
    if command == "trio":
        from . import trio

        return trio.handle(args)
    if command == "files":
        from . import ios_files

        return ios_files.handle(args)
    if command == "scan":
        from . import scan

        return scan.handle(args)
    if command == "harmony":
        from . import harmony

        return harmony.handle(args)
    if command == "android":
        from . import android

        return android.handle(args)
    if command == "check-video":
        from .media_check import check

        return check(**{k: v for k, v in vars(args).items() if k not in ("cmd", "pretty")})
    if command == "doctor":
        return devices.doctor()
    if command == "new":
        from .scaffold import new

        return new(
            args.directory,
            args.name,
            args.bundle,
            template=args.template,
            title=args.title,
            resources=args.resource,
        )
    if command == "devices":
        return devices.catalog()
    if command == "ls":
        return devices.list_all()
    if command == "schema":
        from .contract import catalog

        return catalog()
    if command in ("client", "client-mcp"):
        from .client import Client, GatewaySession, private_url

        url = private_url(args.url_file)
        if command == "client-mcp":
            from .mcp import serve

            return serve(GatewaySession(url))
        return Client(url).call(args.op, json_input(args.args), args.request_id)
    if command == "matrix":
        from .matrix import matrix

        options = None
        if remainder or args.image or args.docker:
            options = {
                "command": remainder,
                "docker": args.docker,
                "image": args.image,
                "steps": args.steps,
                "timeout": args.timeout,
            }
        return matrix(
            read_config(args, "copy"),
            json_input("@" + args.file),
            args.device or [None],
            args.runtime,
            args.jobs,
            args.experiment,
            not args.no_recall,
            options=options,
        )
    name = args.name
    if command == "score":
        if not name:
            return learning.summarize(cohorts=args.cohorts)
        from .assignment import read_task

        task = read_task(devices.load(name))
        return learning.summarize(task["project"], task["digest"], cohorts=args.cohorts)
    if command in ("demo", "up"):
        demo = command == "demo"
        cfg = (
            configure(host.EXAMPLE, profile=args.profile, mode=args.mode)
            if demo
            else read_config(args, args.mode)
        )
        session = provision(name, cfg, args.device, args.runtime, reuse=demo or args.reuse)
        if demo or args.run:
            launched = session.call("run")
            return {"sandbox": session.call("status"), "launch": launched, "console": f"./harbor serve {name}"}
        return session.call("status")
    if command == "exercise":
        return host.exercise(name, args.profile, args.experiment, not args.no_recall, args.device, args.runtime)
    if command in ("rm", "reset", "stop"):
        return manage(name, command, getattr(args, "discard", False))
    if command == "fork":
        return host.fork(name, args.destination, args.boot)
    if command in ("mcp", "serve", "connect"):
        session = host.bound(name, edit=args.edit, device_only=args.device_only)
        if command == "serve":
            from .gateway import serve

            local = None
            if (
                args.android
                or args.android_home
                or args.codex_cli
                or args.movie is not None
                or args.harmony_target is not None
                or args.harmony_bundle is not None
                or (not args.device_only and "runtime" in session.state()["config"].get("touchrig", []))
            ):
                from .local_console import LocalConsole

                require(not args.device_only, "paired tools require build access")
                require(not (args.docker and args.codex_cli), "model CLI requires a native console")
                local = LocalConsole(
                    session,
                    android_home=args.android_home or (home() if args.android else None),
                    harmony_target=args.harmony_target,
                    harmony_bundle=args.harmony_bundle,
                    movie=args.movie,
                    codex=args.codex_cli,
                )
            return serve(session, args.port, args.docker, local=local)
        if args.identity and args.identity != session.identity:
            raise Failure("INSTANCE_CHANGED", "The sandbox was replaced. Regenerate the MCP configuration.", 3)
        if args.task_id and args.task_id != (session.task_id or "none"):
            raise Failure("TASK_CHANGED", "The assignment changed. Regenerate the MCP configuration.", 3)
        options = ["--edit"] if args.edit else (["--device-only"] if args.device_only else [])
        if args.android or args.android_home:
            from .android_console import AndroidConsole
            from .pairing import PairedSession

            require(not args.device_only, "pairing requires build and debug access")
            console = AndroidConsole(args.android_home or home())
            paired = PairedSession(session, console)
            if args.android_binding and args.android_binding != paired.binding:
                raise Failure("INSTANCE_CHANGED", "The Android binding changed. Reconnect to the pair.", 3)
            options += ["--android-home", str(console.home), "--android-binding", paired.binding]
        else:
            require(not args.android_binding, "pair an Android device first")
            paired = session
        if command == "mcp":
            from .mcp import serve

            return serve(paired)
        return {
            "mcpServers": {
                "simharbor-" + name: {
                    "command": str(host.ROOT / "harbor"),
                    "args": [
                        "mcp",
                        name,
                        "--identity",
                        session.identity,
                        "--task-id",
                        session.task_id or "none",
                        *options,
                    ],
                    "env": {"SIMHARBOR_HOME": str(home())},
                }
            }
        }
    session = Session(name)
    if command == "codex":
        from .codex_cli import execute

        text = sys.stdin.read(601) if args.instruction == "-" else args.instruction
        return execute(host.bound(name), text, args.request_id)
    if command == "path":
        state = session.state()
        return {
            "sandbox": str(devices.path_for(name)),
            "workspace": str(workspace(state)) if state["config"].get("mode") else None,
            "source": state["config"].get("source"),
        }
    if command == "recover":
        return host.recover(session)
    if command == "media":
        return host.media(session, args.files)
    if command == "push":
        from .notifications import cli_payload

        return session.call("app.push", {"payload": cli_payload(args)}, args.request_id)
    if command == "route":
        from .ios_device import route_args

        action, params = route_args(args)
        return session.call(action, params, args.request_id)
    if command in ("notify", "defaults", "clipboard"):
        from .ios_tools import local

        return local(session, args)
    if command == "profile":
        from .ios_profile import capture

        return capture(session, args.seconds, args.include)
    if command in ("list-apps", "uninstall", "reset-keychain"):
        from .ios_apps import local

        return local(session, args)
    if command == "install":
        return host.install(session, args.package)
    if command == "launch":
        return host.launch(session, args.env, args.arg, args.wait_for_debugger)
    if command == "inspect":
        return host.inspect(session, args.stop_id, args.command, args.expr)
    if command == "lldb":
        return host.lldb(session, remainder, args.dsym)
    if command == "task":
        return host.assign(session, json_input("@" + args.file), args.experiment, not args.no_recall, args.review)
    if command == "pull":
        from .delivery import pull

        return pull(session, args.file, args.output)
    if command == "deliver":
        from .delivery import deliver

        return deliver(session, args.output)
    if command == "export":
        return host.export(session, args.output, args.allow_unverified)
    if command == "loop":
        from .driver import loop

        return loop(
            session,
            remainder,
            example=args.example,
            docker=args.docker,
            image=args.image,
            steps=args.steps,
            timeout=args.timeout,
        )
    op, params = operation(args)
    return session.call(op, params, getattr(args, "request_id", None))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["cloud"]:
        from .cloud_cli import main as cloud_main

        return cloud_main(argv[1:])
    if argv[:1] == ["touchrig"]:
        return rig.native(argv[1:])
    remainder = []
    if "--" in argv:
        index = argv.index("--")
        remainder, argv = argv[index + 1 :], argv[:index]
    args = parser().parse_args(argv)
    exit_code = 0
    try:
        require(
            not remainder or args.cmd in ("loop", "matrix", "lldb", "workspace"), "unexpected arguments after --"
        )
        data = handle(args, remainder)
        if (
            args.cmd in ("mcp", "client-mcp", "serve", "lldb")
            or getattr(args, "android_action", None) == "mcp"
            or getattr(args, "harmony_action", None) == "mcp"
            or getattr(args, "workspace_action", None) == "mcp"
        ):
            return data or 0
        if (
            args.cmd == "doctor"
            or getattr(args, "android_action", None) == "doctor"
            or getattr(args, "harmony_action", None) == "doctor"
        ) and not data["ready"]:
            exit_code = 3
        if args.cmd in ("trio", "harmony", "workspace") and data.get("phase") in ("failed", "blocked"):
            exit_code = 1 if data["phase"] == "failed" else 3
        if args.cmd in ("loop", "verify") or getattr(args, "op", None) == "agent.verify":
            if data["phase"] != "verified":
                exit_code = 3 if data.get("last", {}).get("status") == "blocked" else 1
        if args.cmd == "codex" and data["operation"] == "agent.verify" and data["result"]["phase"] != "verified":
            exit_code = 3 if data["result"].get("last", {}).get("status") == "blocked" else 1
        if args.cmd in ("matrix", "check-video") and not data["passed"]:
            exit_code = 1
        if (
            args.cmd in ("motion-check", "motion-compare", "motion-fit", "motion-verify", "motion-sync")
            or getattr(args, "op", None) in ("touchrig.motion", "android.touchrig.motion")
            or (args.cmd in ("android", "harmony") and getattr(args, "operation", None) == "motion")
        ):
            exit_code = {"passed": 0, "failed": 1}.get(data["outcome"], 3)
        if getattr(args, "op", None) == "android.verify" and data["phase"] != "verified":
            exit_code = 1 if data["phase"] == "failed" else 3
        response = data if args.cmd == "connect" else {"ok": True, "data": data}
    except Failure as exc:
        response, exit_code = {"ok": False, "error": exc.public()}, exc.exit_code
    except (OSError, UnicodeError) as exc:
        response, exit_code = {"ok": False, "error": {"code": "IO_ERROR", "message": str(exc)}}, 4
    except KeyboardInterrupt:
        return 130
    print(
        json.dumps(response, ensure_ascii=False, indent=2) if args.pretty else encode(response),
        file=sys.stderr
        if args.cmd == "client-mcp" or getattr(args, "workspace_action", None) == "mcp"
        else sys.stdout,
    )
    return exit_code
