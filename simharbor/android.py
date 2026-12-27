"""Local CLI for a trusted Gradle application or APK on a dedicated Android emulator."""

import contextlib
import hashlib
import re
import secrets
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from . import android_actions, android_apk, android_touchrig, mobile_tools
from .android_device import Device, doctor
from .common import locked, mkdir, now, parse_json, run, write_json
from .contract import OPS, validate
from .errors import Failure, require
from .flows import validate_steps
from .interactions import matches


def register(commands):
    root = commands.add_parser("android", help="Run trusted Gradle apps or APKs on a dedicated headless emulator")
    actions = root.add_subparsers(dest="android_action", required=True)
    android_actions.register(actions)
    android_touchrig.register(actions)
    p = actions.add_parser("mcp", help="Serve MCP over stdio for the current Android instance")
    p.add_argument("--read-only", action="store_true", help="Expose observations, UI waits and diagnostics only")
    actions.add_parser("doctor", help="Inspect the Android CLI tools and AOSP API 35 image")
    p = actions.add_parser("up", help="Create or boot the matching Android sandbox")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--project", "-p", help="Trusted Gradle project root")
    source.add_argument("--apk", help="Single local APK, pinned by SHA-256")
    p.add_argument("--module", default="app", help="Top-level Gradle application module (default app)")
    p.add_argument("--package", required=True)
    p.add_argument("--compact", action="store_true", help="Use a 412x892 mdpi display for motion experiments")
    p.add_argument("--run", action="store_true", help="Build, install and launch")
    p.add_argument("--touchrig", action="store_true", help="Opt into RuntimeKit on each Debug launch")
    actions.add_parser("install", help="Install without launching").add_argument(
        "--apk", help="Local APK matching the bound package"
    )
    p = actions.add_parser("sync", help="Update the installed app only when a trusted APK changes")
    p.add_argument("--apk", required=True, help="Local APK (original path for APK-only devices)")
    p.add_argument("--watch", type=int, metavar="SECONDS", help="Watch updates for 1–600 seconds")
    p.add_argument("--launch", action="store_true", help="Cold launch after each confirmed update")
    for name, help_text in (
        ("boot", "Boot the existing AVD"),
        ("status", "Inspect device, project and build state"),
        ("build", "Assemble the debug APK and check its application ID"),
        ("test", "Run Gradle debug unit tests"),
        ("run", "Install and cold launch the pinned APK or a fresh debug build"),
        ("launch", "Cold launch the installed app"),
        ("tree", "Read the foreground app's accessibility nodes"),
        ("stop", "Stop this emulator and its private adb server"),
        ("down", "Stop and remove this managed AVD and its data"),
    ):
        p = actions.add_parser(name, help=help_text)
        if name in ("build", "test"):
            p.add_argument("--offline", action="store_true", help="Use only the prepared Maven snapshot")
    p = actions.add_parser("logs", aliases=["logcat"], help="Recent logcat lines for the app process")
    p.add_argument("--lines", type=int, default=100)
    p.add_argument("--save", action="store_true", help="Save a private PID and UID filtered JSONL capture")
    p.add_argument("--seconds", type=int, help="Poll the last lines for 1–600 seconds (requires --save)")
    for name, ext in (("screenshot", "PNG"), ("pull", "MP4")):
        p = actions.add_parser(name, help=f"Save the current app's {ext} to a new file")
        p.add_argument("--out", help="New output path, defaults to a private artifact")
        if name == "pull":
            p.add_argument(
                "--file", default="Cutleaf.mp4", help="MP4 filename in the debug app's files directory"
            )
    for name in ("tap", "input", "press", "wait"):
        p = actions.add_parser(
            name,
            help={
                "tap": "Tap a unique control",
                "input": "Type into an editable control",
                "press": "Long press a control",
                "wait": "Assert a matching element or its absence",
            }[name],
        )
        group = p.add_mutually_exclusive_group(required=True)
        group.add_argument("--id", dest="target", help="Short resource ID, e.g. tool_split")
        group.add_argument("--label")
        if name == "input":
            p.add_argument("text")
        if name == "wait":
            p.add_argument("--gone", action="store_true")
            p.add_argument("--timeout-ms", type=int, default=5000)
    p = actions.add_parser("record", help="Capture a bounded MP4, optionally while executing an assertion flow")
    p.add_argument("--seconds", type=int, default=10)
    p.add_argument("--out")
    p.add_argument("--flow")
    p = actions.add_parser("swipe", help="Drag between two display points in physical pixels")
    for key in ("x1", "y1", "x2", "y2"):
        p.add_argument("--" + key, type=int, required=True)
    p.add_argument("--duration", type=int, default=500, help="Drag duration in milliseconds")
    p = actions.add_parser("media", help="Copy a local MP4 to Movies on this emulator")
    p.add_argument("file")
    p = actions.add_parser("debug", help="Break once in the current debug app and resume automatically")
    p.add_argument("--at", required=True, metavar="PACKAGE.CLASS:LINE")
    p.add_argument("--tap-id", required=True, help="Unique resource ID to trigger the breakpoint")
    p = actions.add_parser("verify", help="Run local JSON steps and capture the final assertion and screen")
    p.add_argument("file")


def build(device, test=False, *, offline=False):
    if "apkDigest" in device.state:
        raise Failure("NO_PROJECT", "APK-only instances do not have Gradle tasks.", 3)
    project = Path(device.state["project"])
    module = device.state.get("module", "app")
    folder = mkdir(device.base / "builds" / secrets.token_hex(8))
    task = f":{module}:testDebugUnitTest" if test else f":{module}:assembleDebug"
    log = folder / "gradle.log"
    repo = Path(__file__).resolve().parents[1]
    flags = ["--console=plain", "--no-scan", "-Pandroid.builder.sdkDownload=false"]
    if device.state.get("touchrig") is True:
        flags.extend(
            [
                "-Psimharbor.touchrig=true",
                "-Pkotlin.compiler.execution.strategy=in-process",
                f"-Psimharbor.touchrigSdk={repo / 'vendor/touchrig/providers/android-runtime'}",
            ]
        )
    mirror = mobile_tools.maven()
    require(type(offline) is bool, "offline flag")
    if offline and not mirror.is_dir():
        raise Failure("OFFLINE_MISSING", "Prepare the Maven snapshot with ./scripts/android-offline first.", 3)
    if offline or (
        mirror.is_dir()
        and (project == repo / "examples/Cutleaf/android" or device.state.get("cutleafSnapshot") is True)
    ):
        flags.extend(
            [
                "--offline",
                "--init-script",
                repo / "deploy/android-offline.gradle",
                f"-Dsimharbor.mavenDir={mirror}",
            ]
        )
    run(
        [device.paths["gradle"], *flags, task],
        cwd=project,
        env=device.env,
        timeout=600,
        log=log,
    )
    result = {"task": task, "log": str(log)}
    if test:
        results = project / module / "build/test-results/testDebugUnitTest"
        summary = dict.fromkeys(("tests", "skipped", "failures", "errors"), 0)
        for path in results.glob("TEST-*.xml"):
            require(path.is_file() and project in path.resolve().parents, "test report")
            try:
                suite = ET.parse(path).getroot()
                for key in summary:
                    summary[key] += int(suite.get(key, "0"))
            except (ValueError, ET.ParseError):
                raise Failure("INVALID_REPORT", "Cannot read Android unit test results.", 3) from None
        if not summary["tests"] or summary["tests"] == summary["skipped"]:
            raise Failure("NO_TESTS", "No executed debug unit tests were reported.", 3, log=str(log))
        if summary["failures"] or summary["errors"]:
            raise Failure("TEST_FAILED", "Android debug unit tests failed.", 1, log=str(log), summary=summary)
        result["summary"] = summary
    else:
        source = project / module / "build/outputs/apk/debug" / f"{module}-debug.apk"
        require(source.is_file() and not source.is_symlink() and project in source.resolve().parents, "debug APK")
        apk = folder / "app-debug.apk"
        data = source.read_bytes()
        apk.write_bytes(data)
        android_apk.inspect(device, apk, device.state["package"])
        result.update(apk=str(apk), sha256=hashlib.sha256(data).hexdigest())
        device.state["build"] = result
        write_json(device.file, device.state)
    return result


PICKER = "com.android.documentsui"


def foreground(device):
    package = device.state["package"]
    # Window transitions briefly expose a null focus. Retry only the read, never an input.
    for attempt in range(6):
        window = device.command("shell", "dumpsys", "window", "displays")
        focus = re.search(r"mCurrentFocus=Window\{[^}\n]*\s([.A-Za-z_0-9]+)/([^ }\n]+)", window)
        if focus or attempt == 5:
            break
        time.sleep(0.15)
    if focus and focus[1] == package:
        return package
    if focus and focus[1] == PICKER and focus[2] == PICKER + ".picker.PickActivity":
        stack = device.command("shell", "dumpsys", "activity", "activities")
        top = re.split(r"\* Hist\s+#\d+: ", stack, maxsplit=2)
        if (
            len(top) > 1
            and top[1]
            and top[1].splitlines()[0].endswith("}")
            and (
                " u0 " + PICKER + "/.picker.PickActivity " in top[1].splitlines()[0]
                and " launchedFromPackage=" + package + " " in top[1]
                and re.search(
                    r"Intent \{ act=android\.intent\.action\.OPEN_DOCUMENT [^\n]* typ=video/(?:mp4|\*) ", top[1]
                )
            )
        ):
            return PICKER
    raise Failure("APP_NOT_FOREGROUND", "Bring the bound app to the foreground first.", 3)


def dimensions(device):
    sizes = re.findall(r"(?:Physical|Override) size: (\d+)x(\d+)", device.command("shell", "wm", "size"))
    if not sizes:
        raise Failure("SCREEN_UNAVAILABLE", "Cannot determine Android display dimensions.", 3)
    return tuple(map(int, sizes[-1]))


def swipe(device, x1, y1, x2, y2, duration=500):
    require(
        all(type(val) is int for val in (x1, y1, x2, y2, duration)) and 50 <= duration <= 5000, "swipe parameters"
    )
    width, height = dimensions(device)
    require(0 <= x1 < width and 0 <= x2 < width and 0 <= y1 < height and 0 <= y2 < height, "swipe within display")
    with android_touchrig.trace(
        device, "swipe", x=x1 / width, y=y1 / height, endX=x2 / width, endY=y2 / height
    ) as event:
        foreground(device)
        device.command("shell", "input", "swipe", x1, y1, x2, y2, duration)
    return {"sent": True, **event}


def tap_point(device, x, y, width, height):
    require(0 <= x < width and 0 <= y < height, "tap within display")
    with android_touchrig.trace(device, "tapPoint", x=x / width, y=y / height) as event:
        foreground(device)
        device.command("shell", "input", "tap", x, y)
    return {"sent": True, **event}


def media(device, file):
    path = Path(file).expanduser().resolve()
    require(
        path.is_file() and path.suffix.lower() == ".mp4" and path.stat().st_size <= 512 * 1024 * 1024,
        "local MP4 up to 512 MiB",
    )
    with path.open("rb") as stream:
        require(stream.read(8)[4:] == b"ftyp", "MP4 header")
    name = "Harbor-" + secrets.token_hex(6) + ".mp4"
    dest = "/sdcard/Movies/" + name
    device.command("push", path, dest, timeout=180)
    device.command(
        "shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", "file://" + dest
    )
    for _ in range(20):
        names = device.command(
            "shell",
            "content",
            "query",
            "--uri",
            "content://media/external/video/media",
            "--projection",
            "_display_name",
        )
        if "_display_name=" + name in names:
            return {"name": name, "bytes": path.stat().st_size}
        time.sleep(0.3)
    raise Failure("MEDIA_PENDING", "Copied MP4, but media indexing is not yet confirmed.", 3, name=name)


def _wait_for_launch(device, package):
    # am start -W can report success while the launcher still owns focus
    # during a cold boot. Poll only reads. Never resend the intent or UI input.
    deadline = time.monotonic() + 15
    while True:
        try:
            if foreground(device) == package:
                return
        except Failure as exc:
            if exc.code != "APP_NOT_FOREGROUND":
                raise
        if time.monotonic() >= deadline:
            raise Failure("APP_NOT_FOREGROUND", "The launched app did not gain foreground focus.", 3)
        time.sleep(0.25)


def launch(device, install=False):
    result = android_apk.install(device) if install else {}
    package = device.state["package"]
    launcher = ["-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER"]
    resolved = device.command("shell", "cmd", "package", "resolve-activity", "--brief", *launcher, package)
    component = resolved.splitlines()[-1] if resolved else ""
    if not re.fullmatch(re.escape(package) + r"/[.a-zA-Z_][.a-zA-Z_0-9]*", component):
        raise Failure("LAUNCH_FAILED", "Cannot resolve a launcher in the bound package.", 3)
    if device.state.get("touchrig") is True:
        android_touchrig.disconnect(device)
        launcher += ["--ez", "apploopRuntime", "true"]
    out = device.command("shell", "am", "start", "-W", "-S", *launcher, "-n", component)
    if "Status: ok" not in out:
        raise Failure("LAUNCH_FAILED", "Could not start the application.", 3, detail=out[-500:])
    _wait_for_launch(device, package)
    if device.state.get("touchrig") is True:
        try:
            result["stream"] = android_touchrig.execute(device, "stream.connect", {}, allow_writes=True)
        except Failure as error:
            error.details.update(launched=True, installed=install)
            raise
    return {**result, "package": package, "serial": device.serial, "launched": True}


def logs(device, lines):
    require(1 <= lines <= 1000, "lines")
    pid = device.command("shell", "pidof", "-s", device.state["package"], check=False)
    if not pid or not pid.isdecimal():
        raise Failure("APP_NOT_RUNNING", "No running app process.", 3)
    out = device.command("logcat", "-d", "--pid=" + pid, "-t", str(lines))
    return {"pid": int(pid), "lines": out.splitlines()[-lines:]}


def screen(device):
    foreground(device)
    data = device.command("exec-out", "screencap", "-p", binary=True)
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise Failure("CAPTURE_FAILED", "Invalid screenshot.", 3)
    return data


def check_movie(filename):
    require(isinstance(filename, str) and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,79}\.mp4", filename), "file")


def artifact(device, out=None, filename=None):
    if filename is None:
        data = screen(device)
        extension = ".png"
    else:
        check_movie(filename)
        app = ["run-as", device.state["package"]]
        remote = "files/" + filename
        stat = ["shell", *app, "stat", "-c", "%F:%s:%i:%Y", remote]
        before = device.command(*stat, check=False)
        size = re.fullmatch(r"regular file:(\d{1,10}):\d+:\d+", before or "")
        if not size or not 0 < int(size[1]) <= 512 * 1024 * 1024:
            raise Failure("EXPORT_MISSING", "Expected a regular MP4 up to 512 MiB. Export in the app first.", 3)
        data = device.command("exec-out", *app, "head", "-c", size[1], remote, binary=True, timeout=120)
        if len(data) != int(size[1]) or device.command(*stat, check=False) != before:
            raise Failure("DOCUMENT_CHANGED", "Wait for export to finish, then pull again.", 3)
        if data[4:8] != b"ftyp" or b"moov" not in data or b"mdat" not in data:
            raise Failure("EXPORT_MISSING", "No complete MP4 found in the debug app's files directory.", 3)
        extension = ".mp4"
    path = (
        Path(out).expanduser().absolute()
        if out
        else mkdir(device.root / "artifacts") / (secrets.token_hex(8) + extension)
    )
    try:
        with path.open("xb") as stream:
            stream.write(data)
    except FileExistsError:
        raise Failure("OUTPUT_EXISTS", "Choose a new output file.") from None
    return {"path": str(path), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def parse_tree(xml, package):
    end = "</hierarchy>"
    try:
        root = ET.fromstring(xml[: xml.index(end) + len(end)])
    except (ValueError, ET.ParseError):
        raise Failure("UI_UNAVAILABLE", "Could not read the UI Automator hierarchy.", 3) from None
    nodes = []
    empty_webview = False
    for node in root.iter("node"):
        a = node.attrib
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", a.get("bounds", ""))
        if a.get("package") != package or not bounds:
            continue
        x, y, right, bottom = map(int, bounds.groups())
        if x >= right or y >= bottom:
            continue
        if a.get("class") == "android.webkit.WebView" and not len(node):
            empty_webview = True
        resource = a.get("resource-id", "").removeprefix(package + ":id/")
        nodes.append(
            {
                "id": resource,
                "label": a.get("text") or a.get("content-desc", ""),
                "value": a.get("content-desc", ""),
                "type": a.get("class", ""),
                "enabled": a.get("enabled") == "true",
                "clickable": a.get("clickable") == "true",
                "bounds": [x, y, right, bottom],
            }
        )
    if not nodes:
        raise Failure("UI_UNAVAILABLE", "No visible app nodes.", 3)
    result = {"nodes": nodes, "total": len(nodes), "truncated": False}
    if empty_webview:
        result["diagnosis"] = {
            "code": "WEBVIEW_EMPTY",
            "hint": "No accessible children in a WebView. Wait for a visible target before sending input.",
        }
    return result


def empty_video_recents(snapshot):
    """Recognize only the empty Recent screen in the bound AOSP video picker."""
    if snapshot.get("package") != PICKER or snapshot.get("truncated", True):
        return False
    fields = {(node["id"], node["label"]) for node in snapshot["nodes"]}
    return (
        ("header_title", "Recent files") in fields
        and ("message", "No items") in fields
        and not any(key == "android:id/title" for key, _ in fields)
    )


def tree(device):
    package = foreground(device)

    def read():
        xml = device.command("exec-out", "uiautomator", "dump", "/dev/tty", timeout=20)
        return {**parse_tree(xml, package), "package": package}

    snapshot = read()
    if snapshot.get("diagnosis", {}).get("code") == "WEBVIEW_EMPTY":
        # UI Automator can activate WebView accessibility during the first dump.
        time.sleep(0.2)
        require(foreground(device) == package, "unchanged foreground app")
        snapshot = read()
    if empty_video_recents(snapshot):
        snapshot["diagnosis"] = {
            "code": "PICKER_EMPTY",
            "hint": (
                "Recent files is empty. If the movie was just indexed, return to the app and reopen "
                "the video picker once. Select only the exact injected filename."
            ),
        }
    return snapshot


def check_text(text):
    require(re.fullmatch(r"[a-zA-Z0-9 ._@+-]{1,256}", text), "plain ASCII input")


def interact(device, op, args):
    if op == "ui.type":
        check_text(args["text"])
    deadline = time.monotonic() + args.get("timeoutMs", 5000) / 1000
    while True:
        try:
            snapshot = tree(device)
        except Failure as exc:
            # UI Automator can report a busy hierarchy while a progress dialog animates.
            if op != "ui.wait" or exc.code != "UI_UNAVAILABLE" or time.monotonic() >= deadline:
                raise
            time.sleep(0.15)
            continue
        nodes = snapshot["nodes"]
        found = [node for node in nodes if matches(node, args)]
        if op != "ui.wait":
            break
        unknown_absence = not found and snapshot.get("diagnosis", {}).get("code") == "WEBVIEW_EMPTY"
        if not unknown_absence and bool(found) != args.get("gone", False):
            return {"matched": True, "count": len(found), "element": found[0] if found else None}
        if time.monotonic() >= deadline:
            details = {"expected": args}
            if "diagnosis" in snapshot:
                details["diagnosis"] = snapshot["diagnosis"]
            raise Failure("ASSERTION_FAILED", "UI wait did not match.", 1, **details)
        time.sleep(0.15)
    if len(found) != 1:
        raise Failure("TARGET_NOT_UNIQUE", "Expected exactly one visible control.", 1, count=len(found))
    node = found[0]
    picker_item = (
        snapshot["package"] == PICKER
        and node["id"] == "android:id/title"
        and node["label"].lower().endswith(".mp4")
    )
    if not node["enabled"] or not (node["clickable"] or picker_item):
        raise Failure("NOT_HITTABLE", "The selected control is disabled or not clickable.", 1)
    if op == "ui.type":
        require(node["type"].endswith("EditText"), "editable field")
    if op == "ui.check":
        return {"element": node}
    x, y, right, bottom = node["bounds"]
    point = [(x + right) // 2, (y + bottom) // 2]
    trace = (
        android_touchrig.trace(device, "tap", target=node.get("id"))
        if op == "ui.tap"
        else contextlib.nullcontext({})
    )
    with trace as event:
        require(foreground(device) == snapshot["package"], "unchanged foreground app")
        if op == "ui.press":
            device.command("shell", "input", "swipe", *point, *point, 700)
        else:
            device.command("shell", "input", "tap", *point)
        if op == "ui.type":
            foreground(device)
            device.command("shell", "input", "text", args["text"].replace(" ", "%s"))
    return {"element": node, **event}


def read_steps(path):
    flow = parse_json(Path(path).read_text())
    require(isinstance(flow, dict) and set(flow) == {"steps"}, "steps object")
    steps = flow["steps"]
    validate_steps(steps, acceptance=True)
    for step in steps:
        require(
            step["op"]
            in (
                "ui.wait",
                "ui.check",
                "ui.tap",
                "ui.type",
                "ui.press",
                "ui.point",
                "ui.drag",
                "ui.swipe",
                "app.launch",
                "screenshot",
            )
            or step["op"] in android_actions.FLOW_ACTIONS,
            "Android operation",
        )
        require("observe" not in step.get("args", {}), "observe is unavailable on Android")
        if step["op"] == "ui.type":
            check_text(step["args"]["text"])
        if step["op"] in android_actions.FLOW_ACTIONS:
            android_actions.validate_action(android_actions.FLOW_ACTIONS[step["op"]], step.get("args", {}))
    return steps


def gesture(device, op, args):
    width, height = dimensions(device)

    def point(x, y):
        return round(x * (width - 1)), round(y * (height - 1))

    if op == "ui.swipe":
        x, y = {"up": (0.5, 0.75), "down": (0.5, 0.25), "left": (0.75, 0.5), "right": (0.25, 0.5)}[
            args["direction"]
        ]
        return swipe(device, *point(x, y), *point(1 - x, 1 - y))
    start = point(args["x"], args["y"])
    if op == "ui.drag":
        return swipe(device, *start, *point(args["endX"], args["endY"]))
    return tap_point(device, *start, width, height)


def verify(device, path):
    return run_steps(device, read_steps(path))


def run_steps(device, steps):
    folder = mkdir(device.root / "artifacts" / secrets.token_hex(8))
    report = {"steps": [], "assertions": 0, "created": now(), "report": str(folder / "report.json")}
    try:
        for index, step in enumerate(steps):
            op = step["op"]
            if op == "app.launch":
                result = launch(device)
            elif op in android_actions.FLOW_ACTIONS:
                result = android_actions.execute(device, android_actions.FLOW_ACTIONS[op], step.get("args", {}))
            elif op in ("ui.point", "ui.drag", "ui.swipe"):
                result = gesture(device, op, step["args"])
            elif op == "screenshot":
                result = artifact(device, folder / f"step-{index}.png")
            else:
                result = interact(device, op, step["args"])
            if op in ("ui.check", "ui.wait"):
                report["assertions"] += 1
            report["steps"].append({"op": op, "result": result})
        report["screen"] = artifact(device, folder / "screen.png")
        report["phase"] = "verified"
    except Failure as exc:
        report.update(phase="failed" if exc.exit_code == 1 else "blocked", error=exc.public())
        with contextlib.suppress(Failure, OSError):
            report["screen"] = artifact(device, folder / "failed.png")
        raise Failure(exc.code, str(exc), exc.exit_code, report=report) from None
    finally:
        write_json(folder / "report.json", report)
    return report


def handle(args):
    action = args.android_action
    if action == "mcp":
        from .android_mcp import main

        return main(args.read_only)
    if action == "doctor":
        return doctor()
    if (
        action == "sync"
        or (action in ("perf", "logs", "logcat") and args.seconds is not None)
        or (action in ("logs", "logcat") and args.save)
    ):
        from .android_monitor import capture

        return capture(args)
    with locked("android"):
        device = Device()
        if action == "status":
            return device.status()
        if action in ("stop", "down"):
            return device.down(remove=action == "down")
        if action == "up":
            if args.apk:
                with android_apk.snapshot(device, args.apk, args.package) as (_, digest):
                    device.create(
                        args.apk, args.package, module=args.module, apk_digest=digest, compact=args.compact
                    )
            else:
                device.create(args.project, args.package, module=args.module, compact=args.compact)
            if args.touchrig:
                android_touchrig.set_enabled(device, True)
        if not device.state:
            raise Failure("NOT_FOUND", "Run android up first.", 3)
        if action == "touchrig":
            return android_touchrig.handle(device, args)
        if action in ("up", "boot"):
            device.boot()
            if getattr(args, "run", False):
                launch(device, install=True)
            return device.status()
        if action in ("run", "launch"):
            return launch(device, install=action == "run")
        if action == "install":
            return android_apk.install(device, args.apk)
        if action == "perf" and args.since is not None:
            from .android_monitor import history

            return history(device, args.since)
        if action == "perf" and args.memory:
            return android_actions.perf(device, memory_only=True)
        if action == "battery":
            return android_actions.battery(device, args.mode, getattr(args, "level", None))
        if action == "file":
            from .android_files import transfer

            return transfer(
                device, args.name, source=getattr(args, "source", None), out=getattr(args, "out", None)
            )
        if action == "permission":
            return android_actions.permission(device, args.action, args.service)
        if action == "tunnel":
            return android_actions.tunnel(
                device, args.mode, getattr(args, "device_port", None), getattr(args, "host_port", None)
            )
        if action == "record":
            from .android_record import record

            return record(device, args.seconds, args.out, args.flow)
        op = action.replace("-", "_")
        if op in android_actions.INPUTS:
            return android_actions.execute(
                device, op, {k: getattr(args, k) for k in android_actions.INPUTS[op]["properties"]}
            )
        if action in ("build", "test"):
            return build(device, test=action == "test", offline=args.offline)
        if action in ("logs", "logcat"):
            return logs(device, args.lines)
        if action in ("screenshot", "pull"):
            return artifact(device, args.out, getattr(args, "file", None))
        if action == "tree":
            return tree(device)
        if action in ("tap", "input", "press", "wait"):
            selector = {"target": args.target} if args.target is not None else {"label": args.label}
            if action == "input":
                selector["text"] = args.text
            if action == "wait":
                selector.update(gone=args.gone, timeoutMs=args.timeout_ms)
            op = "ui.type" if action == "input" else "ui." + action
            validate(selector, OPS[op].inputs)
            return interact(device, op, selector)
        if action == "swipe":
            return swipe(device, args.x1, args.y1, args.x2, args.y2, args.duration)
        if action == "media":
            return media(device, args.file)
        if action == "debug":
            from .android_debug import debug

            return debug(device, args.at, args.tap_id)
        if action == "verify":
            return verify(device, args.file)
        raise Failure("INVALID_ARGUMENT", "Unknown Android command.")
