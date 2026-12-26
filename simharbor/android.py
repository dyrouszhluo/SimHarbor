"""Local CLI for a trusted Gradle application on a dedicated Android emulator."""

import contextlib
import hashlib
import re
import secrets
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from .android_device import TOOLS, Device, doctor
from .common import locked, mkdir, now, parse_json, run, write_json
from .errors import Failure, require
from .flows import validate_steps
from .interactions import matches


def register(commands):
    root = commands.add_parser("android", help="Run trusted Gradle apps on a dedicated headless emulator")
    actions = root.add_subparsers(dest="android_action", required=True)
    p = actions.add_parser("mcp", help="Serve MCP over stdio for the current Android instance")
    p.add_argument(
        "--read-only", action="store_true", help="Expose only discovery, status, screen, tree and logs"
    )
    actions.add_parser("doctor", help="Inspect the Android CLI tools and AOSP API 35 image")
    p = actions.add_parser("up", help="Create or boot the matching Android sandbox")
    p.add_argument("--project", "-p", required=True)
    p.add_argument("--package", required=True)
    p.add_argument("--run", action="store_true", help="Build, install and launch")
    for name, help_text in (
        ("boot", "Boot the existing AVD"),
        ("status", "Inspect device, project and build state"),
        ("build", "Assemble the debug APK and check its application ID"),
        ("test", "Run Gradle debug unit tests"),
        ("run", "Build, install and cold launch the debug app"),
        ("launch", "Cold launch the installed app"),
        ("tree", "Read the foreground app's accessibility nodes"),
        ("stop", "Stop this emulator and its private adb server"),
        ("down", "Stop and remove this managed AVD and its data"),
    ):
        actions.add_parser(name, help=help_text)
    p = actions.add_parser("logs", aliases=["logcat"], help="Recent logcat lines for the app process")
    p.add_argument("--lines", type=int, default=100)
    for name, ext in (("screenshot", "PNG"), ("pull", "MP4")):
        p = actions.add_parser(name, help=f"Save the current app's {ext} to a new file")
        p.add_argument("--out", help="New output path, defaults to a private artifact")
        if name == "pull":
            p.add_argument(
                "--file", default="Cutleaf.mp4", help="MP4 filename in the debug app's files directory"
            )
    for name in ("tap", "input"):
        p = actions.add_parser(
            name, help="Tap a unique control" if name == "tap" else "Type into an editable control"
        )
        group = p.add_mutually_exclusive_group(required=True)
        group.add_argument("--id", dest="target", help="Short resource ID, e.g. tool_split")
        group.add_argument("--label")
        if name == "input":
            p.add_argument("text")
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


def build(device, test=False):
    project = Path(device.state["project"])
    folder = mkdir(device.base / "builds" / secrets.token_hex(8))
    task = ":app:testDebugUnitTest" if test else ":app:assembleDebug"
    log = folder / "gradle.log"
    flags = ["--console=plain", "--no-scan", "-Pandroid.builder.sdkDownload=false"]
    mirror = TOOLS / "offline-maven"
    repo = TOOLS.parents[1]
    if project == repo / "examples/Cutleaf/android" and mirror.is_dir():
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
        results = project / "app/build/test-results/testDebugUnitTest"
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
        source = project / "app/build/outputs/apk/debug/app-debug.apk"
        require(source.is_file() and not source.is_symlink() and project in source.resolve().parents, "debug APK")
        apk = folder / "app-debug.apk"
        data = source.read_bytes()
        apk.write_bytes(data)
        info = run([device.paths["aapt"], "dump", "badging", apk], env=device.env)
        if not info.startswith("package: name='" + device.state["package"] + "'"):
            raise Failure("PACKAGE_MISMATCH", "The debug APK does not match the bound application ID.")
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
    foreground(device)
    device.command("shell", "input", "swipe", x1, y1, x2, y2, duration)
    return {"sent": True}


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


def launch(device, install=False):
    result = {}
    if install:
        result = build(device)
        device.command("install", "-r", "-t", result["apk"], timeout=120)
    package = device.state["package"]
    launcher = ["-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER"]
    resolved = device.command("shell", "cmd", "package", "resolve-activity", "--brief", *launcher, package)
    component = resolved.splitlines()[-1] if resolved else ""
    if not re.fullmatch(re.escape(package) + r"/[.a-zA-Z_][.a-zA-Z_0-9]*", component):
        raise Failure("LAUNCH_FAILED", "Cannot resolve a launcher in the bound package.", 3)
    out = device.command("shell", "am", "start", "-W", "-S", *launcher, "-n", component)
    if "Status: ok" not in out:
        raise Failure("LAUNCH_FAILED", "Could not start the application.", 3, detail=out[-500:])
    foreground(device)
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
    for node in root.iter("node"):
        a = node.attrib
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", a.get("bounds", ""))
        if a.get("package") != package or not bounds:
            continue
        x, y, right, bottom = map(int, bounds.groups())
        if x >= right or y >= bottom:
            continue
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
    return {"nodes": nodes, "total": len(nodes), "truncated": False}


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
    xml = device.command("exec-out", "uiautomator", "dump", "/dev/tty", timeout=20)
    snapshot = {**parse_tree(xml, package), "package": package}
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
        if bool(found) != args.get("gone", False):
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
    if op != "ui.check":
        x, y, right, bottom = node["bounds"]
        require(foreground(device) == snapshot["package"], "unchanged foreground app")
        device.command("shell", "input", "tap", (x + right) // 2, (y + bottom) // 2)
        if op == "ui.type":
            foreground(device)
            device.command("shell", "input", "text", args["text"].replace(" ", "%s"))
    return {"element": node}


def verify(device, path):
    flow = parse_json(Path(path).read_text())
    require(isinstance(flow, dict) and set(flow) == {"steps"}, "steps object")
    steps = flow["steps"]
    validate_steps(steps, acceptance=True)
    for step in steps:
        require(
            step["op"] in ("ui.wait", "ui.check", "ui.tap", "ui.type", "app.launch", "screenshot"),
            "Android operation",
        )
        require("observe" not in step.get("args", {}), "observe is unavailable on Android")
        if step["op"] == "ui.type":
            check_text(step["args"]["text"])
    folder = mkdir(device.root / "artifacts" / secrets.token_hex(8))
    report = {"steps": [], "assertions": 0, "created": now(), "report": str(folder / "report.json")}
    try:
        for index, step in enumerate(steps):
            op = step["op"]
            if op == "app.launch":
                result = launch(device)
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
    with locked("android"):
        device = Device()
        if action == "status":
            return device.status()
        if action in ("stop", "down"):
            return device.down(remove=action == "down")
        if action == "up":
            device.create(args.project, args.package)
        if not device.state:
            raise Failure("NOT_FOUND", "Run android up first.", 3)
        if action in ("up", "boot"):
            device.boot()
            if getattr(args, "run", False):
                launch(device, install=True)
            return device.status()
        if action in ("run", "launch"):
            return launch(device, install=action == "run")
        if action in ("build", "test"):
            return build(device, test=action == "test")
        if action in ("logs", "logcat"):
            return logs(device, args.lines)
        if action in ("screenshot", "pull"):
            return artifact(device, args.out, getattr(args, "file", None))
        if action == "tree":
            return tree(device)
        if action in ("tap", "input"):
            selector = {"target": args.target} if args.target is not None else {"label": args.label}
            if action == "input":
                selector["text"] = args.text
            return interact(device, "ui.type" if action == "input" else "ui.tap", selector)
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
