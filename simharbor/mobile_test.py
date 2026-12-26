"""Host-only Appium and Maestro adapters. Never register these with a remote transport."""

import argparse
import contextlib
import http.client
import importlib.util
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from . import devices, runtime, worker
from .android_device import Device
from .build import product_info
from .common import checked_name, encode, home, locked, mkdir, parse_json, stop_process
from .errors import Failure, require
from .session import idle


def environment():
    # Never pass a bearer token, a different transport, or implicit runner switches.
    prefixes = ("SIMHARBOR_", "SIMCTL_CHILD_", "ANDROID_", "ADB_", "APPIUM_", "MAESTRO_", "PYTEST_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(prefixes)}
    for key in ("APPIUM_HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if key in os.environ:
            env[key] = os.environ[key]
    env.update(MAESTRO_CLI_NO_ANALYTICS="1", MAESTRO_CLI_NO_UPDATES="1")
    return env


def probe(name):
    tool = shutil.which(name)
    if not tool:
        return {"ready": False, "reason": "TOOL_MISSING"}

    def read(*args):
        return subprocess.check_output(
            [tool, *args],
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=environment(),
            timeout=15,
            text=True,
        ).strip()

    try:
        found = re.search(r"(?m)^v?(\d+\.\d+\.\d+)(?:[-+][^\n]+)?$", read("--version"))
        if not found:
            return {"ready": False, "reason": "VERSION_UNKNOWN"}
        result = {"ready": True, "version": found[1]}
        if name == "appium":
            if not found[1].startswith("3."):
                return {**result, "ready": False, "reason": "APPIUM_3_REQUIRED"}
            raw = parse_json(read("driver", "list", "--installed", "--json"))
            require(isinstance(raw, dict), "Appium drivers")
            drivers = [
                d
                for d in ("xcuitest", "uiautomator2")
                if d in raw and isinstance(raw[d], dict) and raw[d].get("installed", True) is True
            ]
            result["drivers"] = drivers
            if not drivers:
                result.update(ready=False, reason="DRIVER_MISSING")
        return result
    except (OSError, subprocess.SubprocessError, Failure, UnicodeError):
        return {"ready": False, "reason": "PROBE_FAILED"}


def target(ios):
    env = environment()
    if ios:
        state = devices.load(ios)
        if devices.verify(state) != "Booted":
            raise Failure("NOT_BOOTED", "Boot the registered simulator first.", 3)
        idle(state)
        app = runtime.installed(state)
        bundle = app.get("bundleId")
        require(
            isinstance(bundle, str)
            and re.fullmatch(r"[A-Za-z0-9.-]+", bundle)
            and state["config"].get("bundleId") in (None, bundle),
            "registered bundle",
        )
        container = runtime.container(state)
        info = product_info(container, bundle)
        executable = container / info["executable"]
        if executable.is_symlink() or runtime.binary_digest(executable) != app.get("binary"):
            raise Failure("APP_CHANGED", "Reinstall the managed app before testing.", 3)
        udid = state["udid"]
        caps = {
            "platformName": "iOS",
            "appium:automationName": "XCUITest",
            "appium:bundleId": bundle,
            "appium:shutdownOtherSimulators": False,
            # XCUITest isHeadless=true can close *every* Simulator UI on this Mac.
        }
        maestro = ["--platform", "ios", "--device", udid]
        instance = state["id"]
    else:
        device = Device()
        if device.status()["state"] != "booted":
            raise Failure("NOT_BOOTED", "Start the dedicated Android emulator first.", 3)
        state = device.state
        bundle = state["package"]
        udid = device.serial
        instance = state["avd"]
        resolved = device.command(
            "shell",
            "cmd",
            "package",
            "resolve-activity",
            "--brief",
            "-a",
            "android.intent.action.MAIN",
            "-c",
            "android.intent.category.LAUNCHER",
            bundle,
        )
        component = resolved.splitlines()[-1] if resolved else ""
        if not re.fullmatch(re.escape(bundle) + r"/[.A-Za-z_][.A-Za-z_0-9]*", component):
            raise Failure("NO_APP", "Install the bound package with a launcher activity first.", 3)
        caps = {
            "platformName": "Android",
            "appium:automationName": "UiAutomator2",
            "appium:appPackage": bundle,
            "appium:appActivity": component.split("/")[1],
            "appium:adbPort": state["serverPort"],
            "appium:suppressKillServer": True,
        }
        # Maestro's --port takes adbd, not the adb server. This pair belongs to our headless AVD.
        maestro = ["--platform", "android", "--host", "127.0.0.1", "--port", str(state["port"] + 1)]
        env.update({k: v for k, v in device.env.items() if k != "HOME"})
        env["PATH"] = str(device.paths["adb"].parent) + os.pathsep + env.get("PATH", "")
    caps.update({"appium:udid": udid, "appium:noReset": True})
    return {"instance": instance, "appId": bundle, "capabilities": caps, "maestro": maestro}, env


def validate_flow(path, bundle):
    # Narrow, auditable entry header. Included flows and JS are trusted project code.
    require(path.stat().st_size <= 1024 * 1024, "single Maestro flow up to 1 MiB")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeError:
        raise Failure("INVALID_ARGUMENT", "Expected a UTF-8 flow.") from None
    lines = text.splitlines()
    require("---" in lines, "Maestro header separator")
    header = [line for line in lines[: lines.index("---")] if line.strip() and not line.lstrip().startswith("#")]
    allowed = (bundle, "${APP_ID}")
    require(
        header
        and re.fullmatch(
            r"appId:\s*(['\"]?)(" + "|".join(map(re.escape, allowed)) + r")\1\s*(?:#.*)?", header[0]
        ),
        "bound appId on first flow line",
    )
    require(not any("appId" in line or "<<" in line for line in header[1:]), "one literal appId")


def results(path):
    if not path.is_file() or path.is_symlink() or not 0 < path.stat().st_size <= 16 * 1024**2:
        raise Failure("REPORT_MISSING", "No bounded JUnit report from this run.", 3)
    raw = path.read_bytes()
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise Failure("INVALID_REPORT", "Unsupported JUnit document.", 3)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise Failure("INVALID_REPORT", "Invalid JUnit XML.", 3) from None
    require(root.tag in ("testsuites", "testsuite"), "JUnit suite")
    tests = list(root.iter("testcase"))
    if any(e.tag in ("failure", "error") for e in root.iter()) or any(
        any(suite.get(attr, "0") != "0" for attr in ("failures", "errors"))
        for suite in root.iter()
        if suite.tag in ("testsuite", "testsuites")
    ):
        raise Failure("TEST_FAILED", "JUnit reported failed tests.", 1)
    skipped = sum(
        case.find("skipped") is not None or case.get("status") in ("skipped", "notrun", "disabled")
        for case in tests
    )
    if skipped == len(tests):
        raise Failure("NO_TESTS", "JUnit had no executed tests.", 3)
    return {"tests": len(tests), "skipped": skipped}


def execute(argv, cwd, env, log, timeout):
    with log.open("xb") as stream:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Failure(
                "TEST_TIMEOUT", "The test runner timed out. Inspect the device before retrying.", 3
            ) from None
        finally:
            stop_process(proc)
    if code:
        raise Failure("RUNNER_FAILED", "Test runner returned a nonzero exit code.", 1, runnerExit=code)


@contextlib.contextmanager
def appium_server(binary, caps, folder, env):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = "/" + secrets.token_hex(20)
    argv = [
        binary,
        "server",
        "--address",
        "127.0.0.1",
        "--port",
        str(port),
        "--base-path",
        base,
        "--use-drivers",
        caps["appium:automationName"].lower(),
        "--default-capabilities",
        encode(caps),
    ]
    with (folder / "appium.log").open("xb") as log:
        server = subprocess.Popen(
            argv,
            cwd=folder,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 40
            while server.poll() is None and time.monotonic() < deadline:
                with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=1)) as client:
                    try:
                        client.request("GET", base + "/status")
                        response = client.getresponse()
                        if response.status == 200 and parse_json(response.read(65536))["value"]["ready"] is True:
                            break
                    except (OSError, http.client.HTTPException, Failure, KeyError, TypeError):
                        pass
                time.sleep(0.2)
            else:
                raise Failure("APPIUM_START_FAILED", "Appium did not report ready. Check the private log.", 3)
            # Appium 3 can report ready even if the installed driver failed to import.
            driver = caps["appium:automationName"].lower()
            with (folder / "appium.log").open("rb") as startup:
                if f"Could not load driver '{driver}'".encode() in startup.read(128 * 1024):
                    raise Failure(
                        "DRIVER_LOAD_FAILED",
                        "Appium could not load the installed driver. Check its dependencies and private log.",
                        3,
                    )
            yield f"http://127.0.0.1:{port}{base}"
            if server.poll() is not None:
                raise Failure("APPIUM_EXITED", "Appium stopped before the tests finished.", 3)
        finally:
            stop_process(server)


def fixed_session(raw, caps):
    """Appium defaults alone are overridable. Accept only the exact exported W3C target."""
    data = parse_json(raw)
    require(type(data) is dict and set(data) == {"capabilities"}, "W3C request")
    offered = data["capabilities"]
    require(type(offered) is dict and set(offered) <= {"alwaysMatch", "firstMatch"}, "W3C capabilities")
    first = offered.get("firstMatch", [{}])
    require(type(first) is list and len(first) == 1 and type(first[0]) is dict, "one candidate")
    always = offered.get("alwaysMatch", {})
    require(type(always) is dict and not always.keys() & first[0].keys(), "unique capabilities")
    requested = {**always, **first[0]}
    require(
        all(k in caps and type(v) is type(caps[k]) and v == caps[k] for k, v in requested.items()),
        "unchanged capabilities",
    )
    return encode({"capabilities": {"alwaysMatch": caps, "firstMatch": [{}]}}).encode()


@contextlib.contextmanager
def session_gate(upstream, caps, timeout):
    """Reject accidental device overrides by trusted local tests, not a sandbox for foreign code."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from urllib.parse import urlsplit

    backend = urlsplit(upstream)
    prefix = "/" + secrets.token_hex(20)
    sessions = set()

    class Bridge(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_request(self):
            try:
                require(self.path.startswith(prefix + "/") and ".." not in self.path, "local route")
                path = self.path[len(prefix) :]
                length = int(self.headers.get("Content-Length", "0"))
                require(
                    0 <= length <= 8 * 1024**2 and not self.headers.get("Transfer-Encoding"), "bounded request"
                )
                body = self.rfile.read(length)
                creating = self.command == "POST" and path == "/session"
                if creating:
                    body = fixed_session(body, caps)
                elif path != "/status" or self.command != "GET":
                    parts = path.split("/")
                    require(len(parts) >= 3 and parts[1] == "session" and parts[2] in sessions, "owned session")
                with contextlib.closing(
                    http.client.HTTPConnection("127.0.0.1", backend.port, timeout=timeout)
                ) as client:
                    client.request(self.command, backend.path + path, body, {"Content-Type": "application/json"})
                    reply = client.getresponse()
                    result = reply.read(32 * 1024**2 + 1)
                    require(len(result) <= 32 * 1024**2, "bounded response")
                    if creating and reply.status == 200:
                        sid = parse_json(result)["value"]["sessionId"]
                        require(isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid), "session id")
                        sessions.add(sid)
                    status = reply.status
            except (OSError, http.client.HTTPException, Failure, ValueError, KeyError, TypeError):
                result = (
                    b'{"value":{"error":"invalid argument","message":"Expected the fixed SimHarbor session."}}'
                )
                status = 400
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)

        do_POST = do_GET = do_DELETE = handle_request

    with ThreadingHTTPServer(("127.0.0.1", 0), Bridge) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{prefix}"
            if not sessions:
                raise Failure("NO_SESSION", "No Appium session was established through the bound endpoint.", 3)
        finally:
            server.shutdown()
            thread.join()


def runner(path, report):
    if path.suffix == ".py":
        if importlib.util.find_spec("pytest") is None:
            raise Failure("TOOL_MISSING", "Install pytest and your client in this Python environment.", 3)
        return [sys.executable, "-m", "pytest", "--junitxml=" + str(report), str(path)]
    node = shutil.which("node")
    if not node:
        raise Failure("TOOL_MISSING", "Install Node.js with node:test and JUnit reporter support.", 3)
    return [node, "--test", "--test-reporter=junit", "--test-reporter-destination=" + str(report), str(path)]


def run_test(args):
    mode = args.operation
    if mode == "doctor":
        tools = {k: probe(k) for k in ("appium", "maestro")}
        return {"ready": any(t["ready"] for t in tools.values()), **tools}
    if args.ios is not None:
        checked_name(args.ios)
    if mode != "config":
        path = Path(args.flow if mode == "maestro" else args.test).expanduser().absolute()
        extensions = (".yaml", ".yml") if mode == "maestro" else (".py", ".js", ".cjs", ".mjs")
        require(path.suffix in extensions and path.is_file() and not path.is_symlink(), "trusted local test file")
        require(1 <= args.timeout <= 3600, "test timeout in seconds")
        tool = probe(mode)
        driver = "xcuitest" if args.ios else "uiautomator2"
        if not tool["ready"] or (mode == "appium" and driver not in tool["drivers"]):
            raise Failure(
                tool.get("reason", "DRIVER_MISSING"),
                "Check scripts/mobile-test doctor and docs/testing-tools.md.",
                3,
                tool=mode,
            )
        binary = shutil.which(mode)
    with locked(args.ios or "android"):
        config, env = target(args.ios)
        if mode == "config":
            return config
        if args.instance is not None and config["instance"] != args.instance:
            raise Failure("INSTANCE_CHANGED", "The configured device was replaced. Read config again.", 3)
        if mode == "maestro":
            validate_flow(path, config["appId"])
        directory = Path(tempfile.mkdtemp(prefix=mode + "-", dir=mkdir(home() / "runs")))
        report = directory / "junit.xml"
        log = directory / "test.log"
        try:
            if args.ios:
                worker.rpc(devices.load(args.ios, config["instance"]), "unbind")
            if mode == "maestro":
                argv = [
                    binary,
                    *config["maestro"],
                    "test",
                    "--format",
                    "junit",
                    "--output",
                    str(report),
                    "--test-output-dir",
                    str(directory),
                    "-e",
                    "APP_ID=" + config["appId"],
                    str(path),
                ]
                execute(argv, path.parent, env, log, args.timeout)
            else:
                caps = config["capabilities"]
                argv = runner(path, report)
                with (
                    appium_server(binary, caps, directory, env) as server,
                    session_gate(server, caps, args.timeout) as url,
                ):
                    execute(
                        argv,
                        path.parent,
                        {**env, "SIMHARBOR_APPIUM_URL": url, "SIMHARBOR_CAPABILITIES": encode(caps)},
                        log,
                        args.timeout,
                    )
            if target(args.ios)[0] != config:
                raise Failure(
                    "INSTANCE_CHANGED", "Binding changed during the test. Results were not accepted.", 3
                )
            summary = results(report)
        except Failure as exc:
            exc.details["evidence"] = str(directory)
            raise
    return {"phase": "verified", "tool": mode, "instance": config["instance"], "report": str(report), **summary}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(dest="operation", required=True)
    modes.add_parser("doctor", help="Probe installed CLI versions and Appium drivers without a device")
    for name in ("config", "maestro", "appium"):
        p = modes.add_parser(name, allow_abbrev=False)
        platform = p.add_mutually_exclusive_group(required=True)
        platform.add_argument("--ios", metavar="NAME", help="Registered iOS simulator name")
        platform.add_argument("--android", action="store_true", help="Current dedicated Android emulator")
        if name != "config":
            p.add_argument(
                "--flow" if name == "maestro" else "--test", required=True, help="Trusted local test file"
            )
            p.add_argument("--instance", help="Require the instance ID returned by config")
            p.add_argument("--timeout", type=int, default=300, help="Test process timeout, 1–3600 seconds")
    args = parser.parse_args(argv)
    try:
        data = run_test(args)
        print(encode({"ok": True, "data": data}))
        return 3 if data.get("ready") is False else 0
    except Failure as exc:
        print(encode({"ok": False, "error": exc.public()}))
        return exc.exit_code
    except OSError:
        print(encode({"ok": False, "error": {"code": "LOCAL_IO", "message": "Check local tools and files."}}))
        return 4
    except KeyboardInterrupt:
        return 130
