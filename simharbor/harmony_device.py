"""HDC client limited to a named, authorized target and a specific application."""

import contextlib
import hashlib
import os
import re
import secrets
import struct
import tempfile
import time
from pathlib import Path

from .common import atomic, mkdir, now, parse_json, run, write_json
from .errors import Failure, require
from .flows import validate_steps
from .harmony_tools import artifacts, check_bundle, inspect_hap, tools
from .interactions import matches

TARGET = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}")
INPUT = re.compile(r"[a-zA-Z0-9_@+.][a-zA-Z0-9._@+-]{0,199}")
BOUNDS = re.compile(r"\[(\d{1,5}),(\d{1,5})\]\[(\d{1,5}),(\d{1,5})\]")


def hdc_path():
    path = tools()["hdc"]
    if not path:
        raise Failure("TOOL_MISSING", "Set HDC to your HarmonyOS Device Connector executable.", 3)
    return path


# The worker handles a single job per process. Match the scope of the HDC
# port environment variable, including any helpers running in another thread.
_private_server = None


@contextlib.contextmanager
def private_server(executable, port, process, owns_listener):
    global _private_server
    require(_private_server is None, "one private HDC server per worker")
    _private_server = executable, port, process, owns_listener
    try:
        yield
    finally:
        _private_server = None


def hdc_run(executable, *args, **options):
    server = _private_server
    if server is None:
        return run([executable, *args], **options)

    expected, port, process, owns_listener = server
    if (
        executable != expected
        or os.getenv("OHOS_HDC_SERVER_PORT") != port
        or process.poll() is not None
        or not owns_listener()
    ):
        raise Failure("HDC_LOST", "Cannot confirm the worker's private HDC server.", 3)
    # -p disables automatic startup if the server exits between check and use.
    result = run([executable, "-p", *args], env={"OHOS_HDC_SERVER_PORT": port}, **options)
    if process.poll() is not None:
        raise Failure("HDC_LOST", "The private HDC server exited during a command.", 3)
    return result


def targets(hdc=None):
    listing = hdc_run(hdc or hdc_path(), "list", "targets", "-v", timeout=10)
    devices = []
    for line in listing.splitlines():
        if not line.strip() or line.strip() == "[Empty]":
            continue
        row = line.split()
        if (
            len(row) < 3
            or not TARGET.fullmatch(row[0])
            or row[2] not in ("Connected", "Unauthorized", "Unknown", "Offline", "Ready")
        ):
            raise Failure("HDC_LIST", "Unrecognized hdc list targets -v output. Check your HDC version.", 3)
        devices.append({"target": row[0], "transport": row[1], "state": row[2]})
    return devices


def foreground_bundles(dump):
    # Match state in the same ability record, never 'app state' or a background mission's name.
    active = []
    for record in re.split(r"(?m)^\s*AbilityRecord ID #\d+\s*$", dump)[1:]:
        if re.search(r"(?m)^\s*state #FOREGROUND\b", record):
            names = re.findall(r"(?m)^\s*bundle name \[([a-zA-Z0-9_.]+)\]", record)
            if len(names) != 1:
                raise Failure("UNKNOWN_FOREGROUND", "Cannot identify the foreground ability.", 3)
            active.append(names[0])
    return active


def parse_layout(layout, bundle):
    """UITest merges windows under an anonymous root. Descendants inherit their window's bundle."""
    pending = [(layout, "")]
    nodes = []
    while pending:
        item, owner = pending.pop()
        if not isinstance(item, dict) or not isinstance(item.get("attributes"), dict):
            raise Failure("UI_UNAVAILABLE", "Malformed UITest layout.", 3)
        a = item["attributes"]
        owner = a.get("bundleName") or owner
        if owner and owner != bundle:
            continue
        children = item.get("children", [])
        if not isinstance(children, list):
            raise Failure("UI_UNAVAILABLE", "Malformed UITest children.", 3)
        pending.extend((child, owner) for child in reversed(children))
        bounds = BOUNDS.fullmatch(str(a.get("bounds", "")))
        if owner != bundle or not bounds or a.get("visible") in (False, "false"):
            continue
        x, y, right, bottom = map(int, bounds.groups())
        if x >= right or y >= bottom:
            continue
        nodes.append(
            {
                "id": a.get("id") or a.get("key") or "",
                "label": a.get("text") or a.get("description") or "",
                "value": a.get("text", ""),
                "type": a.get("type", ""),
                "enabled": a.get("enabled") in (True, "true"),
                "clickable": a.get("clickable") in (True, "true"),
                "bounds": [x, y, right, bottom],
            }
        )
    if not nodes:
        raise Failure("UI_UNAVAILABLE", "No visible UITest nodes identified for this bundle.", 3)
    return {"bundle": bundle, "nodes": nodes, "total": len(nodes), "truncated": False}


def png_size(data):
    if not (
        data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        and b"IDAT" in data
        and data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")
    ):
        raise Failure("INVALID_SCREEN", "Expected a complete PNG from UITest.", 3)
    width, height = struct.unpack(">II", data[16:24])
    require(0 < width <= 16384 and 0 < height <= 16384, "screenshot dimensions")
    return width, height


class Device:
    def __init__(self, target, bundle):
        self.managed = target == "@managed"
        require(self.managed or TARGET.fullmatch(target) and target.lower() != "any", "one explicit target ID")
        check_bundle(bundle)
        self.bundle = bundle
        self.hdc = hdc_path()
        self.instance = None
        self.target = self._managed_target() if self.managed else target

    def _managed_target(self):
        from .harmony_emulator import Managed

        paths = tools()
        require(paths["hdc"] == self.hdc, "unchanged HDC executable")
        emulator = Managed(paths)
        identity = (emulator.name, emulator.state["uuid"])
        require(self.instance is None or identity == self.instance, "unchanged emulator identity")
        self.instance = identity
        serial = emulator.status()["target"]
        if not serial:
            raise Failure("TARGET_UNAVAILABLE", "Start the managed emulator first.", 3)
        return serial

    def require_target(self):
        if self.managed:
            require(self._managed_target() == self.target, "unchanged managed emulator")
            return
        connected = [d for d in targets(self.hdc) if d["target"] == self.target]
        if len(connected) != 1 or connected[0]["state"] != "Connected":
            raise Failure(
                "TARGET_UNAVAILABLE", "The selected HDC target is absent, ambiguous or unauthorized.", 3
            )

    def _command(self, *args, timeout=25):
        self.require_target()
        result = hdc_run(self.hdc, "-t", self.target, *args, timeout=timeout)
        if re.search(r"(?im)^\s*(?:\[fail(?:ed)?\]|(?:error|fail):|no target|device not found)", result):
            raise Failure("HDC_ERROR", "HDC rejected the command.", 3, detail=result[:512])
        return result

    def _installed(self):
        listing = self._command("shell", "bm", "dump", "-a")
        names = re.findall(r"\b[a-zA-Z]\w*(?:\.\w+)+\b", listing)
        if not names:
            raise Failure("BUNDLE_LIST", "Cannot read the installed application list.", 3)
        return self.bundle in names

    def _active(self):
        return foreground_bundles(self._command("shell", "aa", "dump", "-l"))

    def _foreground(self):
        if self._active() != [self.bundle]:
            raise Failure("APP_NOT_FOREGROUND", "Expected exactly one foreground ability of the selected app.", 3)

    def status(self):
        return {
            "target": self.target,
            "bundle": self.bundle,
            "installed": self._installed(),
            "foreground": self._active() == [self.bundle],
        }

    def read_hap(self, hap, allow_unsigned_emulator=False):
        path = Path(hap).expanduser()
        data, info = inspect_hap(path)
        if info["bundle"] != self.bundle:
            raise Failure("BUNDLE_MISMATCH", "The HAP does not contain the selected bundle.")
        if allow_unsigned_emulator:
            endpoint = re.fullmatch(r"127\.0\.0\.1:([1-9][0-9]{0,4})", self.target)
            require(endpoint and int(endpoint[1]) <= 65535, "explicit loopback emulator")
        elif path.name.endswith("-unsigned.hap"):
            raise Failure("UNSIGNED_HAP", "Configure HarmonyOS signing and supply the signed HAP.")
        return data, info

    def install(self, hap, replace=False, *, allow_unsigned_emulator=False, expected_sha256=None):
        data, info = self.read_hap(hap, allow_unsigned_emulator)
        if expected_sha256 and info["sha256"] != expected_sha256:
            raise Failure("HAP_CHANGED", "The locally authorized HAP changed.", 3)
        if self._installed() and not replace:
            raise Failure("ALREADY_INSTALLED", "Use --replace only if you intend to update the installed app.")
        # Pin the bytes we inspected. Never pass a mutable source path or a directory to hdc install.
        with tempfile.TemporaryDirectory(dir=artifacts()) as directory:
            source = Path(directory) / "app.hap"
            source.write_bytes(data)
            output = self._command("install", *(["-r"] if replace else []), source, timeout=180)
        if "install bundle successfully" not in output.lower() or not self._installed():
            raise Failure(
                "INSTALL_UNCONFIRMED",
                "Check the device and HAP signing before retrying.",
                3,
                detail=output[-512:],
            )
        return {**info, "target": self.target, "installed": True}

    def launch(self, ability="EntryAbility"):
        require(re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.]{0,127}", ability), "ability name")
        result = self._command("shell", "aa", "start", "-b", self.bundle, "-a", ability)
        if "start ability successfully" not in result.lower():
            raise Failure("LAUNCH_FAILED", "Ability start was not acknowledged.", 3, detail=result[-512:])
        deadline = time.monotonic() + 10
        while self._active() != [self.bundle]:
            if time.monotonic() >= deadline:
                raise Failure("LAUNCH_FAILED", "The bundle did not reach the foreground.", 3)
            time.sleep(0.3)
        return {"target": self.target, "bundle": self.bundle, "ability": ability, "launched": True}

    def stop(self):
        result = self._command("shell", "aa", "force-stop", self.bundle)
        if "force stop process successfully" not in result.lower():
            raise Failure(
                "STOP_FAILED", "Ability manager did not confirm the force-stop.", 3, detail=result[-512:]
            )
        return {"target": self.target, "bundle": self.bundle, "stopped": True}

    def logs(self, lines=100):
        require(type(lines) is int and 1 <= lines <= 500, "lines")
        pid = self._command("shell", "pidof", self.bundle)
        if not re.fullmatch(r"[1-9][0-9]{0,8}", pid):
            raise Failure("NO_PID", "Expected one running main process for this bundle.", 3)
        logs = self._command("shell", "hilog", "-x", "-P", pid, "-z", lines)
        if self._command("shell", "pidof", self.bundle) != pid:
            raise Failure("PROCESS_CHANGED", "The process changed during log capture.", 3)
        return {"pid": int(pid), "lines": logs.splitlines()[-lines:]}

    def _capture(self, screen=False):
        self._foreground()
        name = "simharbor-" + secrets.token_hex(12) + (".png" if screen else ".json")
        remote = "/data/local/tmp/" + name
        try:
            self._command("shell", "uitest", "screenCap" if screen else "dumpLayout", "-p", remote)
            with tempfile.TemporaryDirectory(dir=artifacts()) as directory:
                local = Path(directory) / name
                self._command("file", "recv", remote, local)
                if not local.is_file() or local.is_symlink() or not 0 < local.stat().st_size <= 32 * 1024**2:
                    raise Failure("CAPTURE_FAILED", "UITest did not provide a valid capture.", 3)
                data = local.read_bytes()
            self._foreground()
            return data
        finally:
            # HDC can disappear mid-operation. Never clean up on a different target.
            with contextlib.suppress(Failure, OSError):
                self._command("shell", "rm", "-f", remote)

    def tree(self):
        return parse_layout(parse_json(self._capture()), self.bundle)

    def screen(self):
        data = self._capture(screen=True)
        width, height = png_size(data)
        return data, {"width": width, "height": height, "sha256": hashlib.sha256(data).hexdigest()}

    def screenshot(self, out=None):
        data, info = self.screen()
        path = Path(out).expanduser().absolute() if out else artifacts() / (secrets.token_hex(10) + ".png")
        try:
            atomic(path, data, exclusive=True)
        except FileExistsError:
            raise Failure("OUTPUT_EXISTS", "Choose a new screenshot path.") from None
        return {"path": str(path), **info}

    def _check_points(self, *points):
        require(all(type(n) is int and n >= 0 for xy in points for n in xy), "nonnegative pixel coordinates")
        width, height = png_size(self._capture(screen=True))
        require(all(x < width and y < height for x, y in points), "coordinates within the current display")
        self._foreground()

    def swipe(self, x1, y1, x2, y2, velocity=600):
        require(type(velocity) is int and 200 <= velocity <= 40000, "swipe speed in pixels per second")
        self._check_points((x1, y1), (x2, y2))
        self._command("shell", "uitest", "uiInput", "swipe", x1, y1, x2, y2, velocity)
        return {"sent": True}

    def tap(self, x, y):
        self._check_points((x, y))
        self._command("shell", "uitest", "uiInput", "click", x, y)
        return {"sent": True, "x": x, "y": y}

    def interact(self, op, args):
        require(op in ("ui.tap", "ui.type", "ui.wait", "ui.check"), "Harmony UI operation")
        require(args.get("target") or args.get("label"), "selector")
        if op == "ui.type":
            require(INPUT.fullmatch(args["text"]), "simple ASCII input")
        deadline = time.monotonic() + args.get("timeoutMs", 5000) / 1000
        while True:
            found = [node for node in self.tree()["nodes"] if matches(node, args)]
            if op != "ui.wait":
                break
            if bool(found) != args.get("gone", False):
                return {"matched": True, "count": len(found), "element": found[0] if found else None}
            if time.monotonic() >= deadline:
                raise Failure("ASSERTION_FAILED", "UI wait did not match.", 1, expected=args)
            time.sleep(0.2)
        if len(found) != 1:
            raise Failure("TARGET_NOT_UNIQUE", "Expected exactly one visible control.", 1, count=len(found))
        node = found[0]
        if not node["enabled"] or not node["clickable"]:
            raise Failure("NOT_HITTABLE", "The selected control is disabled or not clickable.", 1)
        if op == "ui.type":
            require(node["type"] in ("TextInput", "TextArea", "Search"), "editable text component")
        if op != "ui.check":
            x, y, right, bottom = node["bounds"]
            command = "inputText" if op == "ui.type" else "click"
            extra = [args["text"]] if op == "ui.type" else []
            self._foreground()
            self._command("shell", "uitest", "uiInput", command, (x + right) // 2, (y + bottom) // 2, *extra)
        return {"element": node}

    def read_flow(self, path):
        path = Path(path).expanduser()
        require(not path.is_symlink() and path.is_file() and path.stat().st_size < 1024**2, "local flow file")
        data = path.read_bytes()
        flow = parse_json(data)
        require(isinstance(flow, dict) and set(flow) == {"steps"}, "steps object")
        steps = flow["steps"]
        validate_steps(steps, acceptance=True)
        for step in steps:
            require(
                step["op"] in ("app.launch", "ui.wait", "ui.check", "ui.tap", "ui.type", "screenshot"),
                "Harmony operation",
            )
            args = step.get("args", {})
            require("observe" not in args, "no observe on HarmonyOS")
            if step["op"] == "ui.type":
                require(INPUT.fullmatch(args["text"]), "simple ASCII input")
        return steps, hashlib.sha256(data).hexdigest()

    def verify(self, path, *, expected_sha256=None):
        steps, digest = self.read_flow(path)
        if expected_sha256 and digest != expected_sha256:
            raise Failure("FLOW_CHANGED", "The locally authorized flow changed.", 3)
        folder = mkdir(artifacts() / secrets.token_hex(10))
        report = {
            "sha256": digest,
            "target": self.target,
            "bundle": self.bundle,
            "steps": [],
            "assertions": 0,
            "created": now(),
            "report": str(folder / "report.json"),
        }
        try:
            for index, step in enumerate(steps):
                op = step["op"]
                if op == "app.launch":
                    result = self.launch()
                elif op == "screenshot":
                    result = self.screenshot(folder / f"step-{index}.png")
                else:
                    result = self.interact(op, step["args"])
                report["steps"].append({"op": op, "result": result})
                if op in ("ui.check", "ui.wait"):
                    report["assertions"] += 1
            report["phase"] = "verified"
        except Failure as exc:
            report.update(phase="failed" if exc.exit_code == 1 else "blocked", error=exc.public())
            raise Failure(exc.code, str(exc), exc.exit_code, report=report) from None
        finally:
            write_json(folder / "report.json", report)
        return report
