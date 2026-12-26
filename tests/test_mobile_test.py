"""The client-facing test adapter is host-local and must never change the selected device."""

import contextlib
import io
import json
import os
import plistlib
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from simharbor import devices
from simharbor import mobile_test as tools
from simharbor.common import encode
from tests.base import Case

APP = "dev.example.probe"

FAKE_MAESTRO = """
import json, os, pathlib, sys
if "--version" in sys.argv:
    print("2.3.1")
    raise SystemExit()
args=sys.argv[1:]
assert not any(k in os.environ for k in ("SIMHARBOR_TOKEN", "SIMHARBOR_URL", "MAESTRO_CLOUD_API_KEY"))
print(json.dumps([args,os.environ.get("ADB_SERVER_SOCKET")]), flush=True)
pathlib.Path(args[args.index("--output")+1]).write_text('<testsuites><testsuite><testcase name="flow"/></testsuite></testsuites>')
"""

FAKE_APPIUM = """
import json, sys
from http.server import HTTPServer, BaseHTTPRequestHandler
if "--version" in sys.argv:
    print("3.1.0")
    raise SystemExit()
if "driver" in sys.argv:
    print('{"uiautomator2":{"installed":true}}')
    raise SystemExit()
def opt(key):
    return sys.argv[sys.argv.index(key)+1]
assert opt("--address") == "127.0.0.1" and opt("--use-drivers") == "uiautomator2"
caps=json.loads(opt("--default-capabilities"))
assert caps["appium:adbPort"]==52000 and caps["appium:udid"]=="emulator-5680"
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        assert self.path==opt("--base-path")+"/status"
        self.send_response(200); self.end_headers()
        self.wfile.write(b'{"value":{"ready":true}}')
    def do_POST(self):
        assert self.path==opt("--base-path")+"/session"
        data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert data["capabilities"]["alwaysMatch"]==caps
        self.send_response(200); self.end_headers()
        self.wfile.write(b'{"value":{"sessionId":"test-session","capabilities":{}}}')
    def do_DELETE(self):
        assert self.path==opt("--base-path")+"/session/test-session"
        self.send_response(200); self.end_headers()
        self.wfile.write(b'{"value":null}')
HTTPServer(("127.0.0.1",int(opt("--port"))), Handler).serve_forever()
"""

NODE_TEST = """
import test from 'node:test'
import assert from 'node:assert/strict'
test("pinned session", async () => {
    const url = process.env.SIMHARBOR_APPIUM_URL
    const caps = JSON.parse(process.env.SIMHARBOR_CAPABILITIES)
    const session = (values) => fetch(url+'/session',{method:'POST',
      body:JSON.stringify({capabilities:{alwaysMatch:values}})})
    assert.equal((await session({...caps,'appium:udid':'unrelated'})).status,400)
    assert.equal((await session({...caps,'appium:adbPort':5037})).status,400)
    assert.equal((await session(caps)).status,200)
    assert.equal((await fetch(url+'/session/foreign',{method:'DELETE'})).status,400)
    assert.equal((await fetch(url+'/session/test-session',{method:'DELETE'})).status,200)
})
"""


class AdapterTests(Case):
    def setUp(self):
        super().setUp()
        self.device = Mock(
            state={"avd": "harbor_1234567890abcdef", "package": APP, "port": 5680, "serverPort": 52000},
            serial="emulator-5680",
            paths={"adb": self.root / "adb"},
            env={"ADB_SERVER_SOCKET": "tcp:127.0.0.1:52000", "ANDROID_SERIAL": "emulator-5680"},
        )
        self.device.status.return_value = {"state": "booted"}
        self.device.command.return_value = f"{APP}/.Main"
        self.flow = self.root / "case example.yaml"
        self.flow.write_text("appId: ${APP_ID}\n---\n- launchApp\n")
        mocks = (
            patch.object(tools, "Device", return_value=self.device),
            patch.dict(
                os.environ,
                PATH=str(self.root) + os.pathsep + os.environ["PATH"],
                SIMHARBOR_TOKEN="private",
                SIMHARBOR_URL="http://private",
                MAESTRO_CLOUD_API_KEY="secret",
                ADB_SERVER_SOCKET="tcp:localhost:5037",
            ),
        )
        for mock in mocks:
            mock.start()
            self.addCleanup(mock.stop)

    def tool(self, name, text):
        path = self.root / name
        path.write_text("#!" + sys.executable + "\n" + text)
        path.chmod(0o700)

    def command(self, *argv, status=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tools.main(list(argv))
        self.assertEqual(code, status, out.getvalue())
        parsed = json.loads(out.getvalue())
        return parsed.get("data", parsed.get("error"))

    def test_missing_tools_and_old_appium_do_not_start_a_session(self):
        with patch.dict(os.environ, PATH=str(self.root)):
            result = self.command("doctor", status=3)
            self.assertFalse(result["ready"])
            self.assertEqual(
                self.command("maestro", "--android", "--flow", str(self.flow), status=3)["code"], "TOOL_MISSING"
            )
            self.tool("appium", "print('2.3.1')")
            self.assertEqual(self.command("doctor", status=3)["appium"]["reason"], "APPIUM_3_REQUIRED")
        self.device.status.assert_not_called()

    def test_ios_requires_ownership_installed_bundle_and_identical_binary(self):
        app = self.root / "Demo.app"
        app.mkdir()
        binary = app / "Demo"
        binary.write_bytes(b"original")
        (app / "Info.plist").write_bytes(
            plistlib.dumps(
                {
                    "CFBundleIdentifier": APP,
                    "CFBundleSupportedPlatforms": ["iPhoneSimulator"],
                    "CFBundleExecutable": "Demo",
                }
            )
        )
        self.state["installed"] = {"bundleId": APP, "binary": tools.runtime.binary_digest(binary)}
        devices.save(self.state)
        with (
            patch.object(
                devices,
                "inventory",
                return_value={self.state["udid"]: {"state": "Booted", "name": self.state["label"]}},
            ),
            patch.object(tools.runtime, "container", return_value=app),
        ):
            data = self.command("config", "--ios", "alpha")
            self.assertEqual(data["instance"], self.state["id"])
            self.assertNotIn("appium:isHeadless", data["capabilities"])
            self.assertFalse(data["capabilities"]["appium:shutdownOtherSimulators"])
            self.assertEqual(data["capabilities"]["appium:bundleId"], APP)
            self.assertEqual(data["maestro"], ["--platform", "ios", "--device", self.state["udid"]])
            binary.write_bytes(b"replacement")
            self.assertEqual(self.command("config", "--ios", "alpha", status=3)["code"], "APP_CHANGED")
            self.state["config"]["bundleId"] = "another.app"
            devices.save(self.state)
            self.assertEqual(self.command("config", "--ios", "alpha", status=2)["code"], "INVALID_ARGUMENT")
        self.device.status.assert_not_called()

    def test_driver_import_failure_overrides_appium_ready(self):
        self.tool(
            "appium",
            FAKE_APPIUM.replace(
                "class Handler",
                """print("Could not load driver 'uiautomator2', so it will not be available.", flush=True)
class Handler""",
            ),
        )
        with patch.object(tools, "runner", return_value=[]), patch.object(tools, "execute") as execute:
            result = self.command("appium", "--android", "--test", __file__, status=3)
        self.assertEqual(result["code"], "DRIVER_LOAD_FAILED")
        execute.assert_not_called()

    def test_android_config_refuses_non_launcher_and_stopped(self):
        result = self.command("config", "--android")
        self.assertEqual(result["capabilities"]["appium:adbPort"], 52000)
        self.assertTrue(result["capabilities"]["appium:suppressKillServer"])
        self.assertEqual(result["capabilities"]["appium:appActivity"], ".Main")
        self.device.command.return_value = "foreign.app/.Main"
        self.assertEqual(self.command("config", "--android", status=3)["code"], "NO_APP")
        self.device.status.return_value = {"state": "stopped"}
        self.assertEqual(self.command("config", "--android", status=3)["code"], "NOT_BOOTED")

    def test_android_maestro_real_process_exact_endpoint_and_report(self):
        self.tool("maestro", FAKE_MAESTRO)
        data = self.command(
            "maestro", "--android", "--flow", str(self.flow), "--instance", self.device.state["avd"]
        )
        self.assertEqual((data["phase"], data["tests"]), ("verified", 1))
        args, server = json.loads(Path(data["report"]).with_name("test.log").read_text())
        self.assertEqual(args[:7], ["--platform", "android", "--host", "127.0.0.1", "--port", "5681", "test"])
        self.assertEqual(args[-1], str(self.flow))
        self.assertIn("APP_ID=" + APP, args)
        self.assertEqual(server, "tcp:127.0.0.1:52000")

    def test_no_test_on_changed_identity_or_other_flow_target(self):
        self.tool("maestro", FAKE_MAESTRO)
        with patch.object(tools, "execute") as execute:
            opts = ("maestro", "--android", "--flow", str(self.flow))
            self.assertEqual(self.command(*opts, "--instance", "other", status=3)["code"], "INSTANCE_CHANGED")
            for header in ("appId: other.app", "appId: dev.example.probe\nappId: other.app", "appId: ${DYNAMIC}"):
                self.flow.write_text(header + "\n---\n- launchApp")
                self.assertEqual(self.command(*opts, status=2)["code"], "INVALID_ARGUMENT")
            execute.assert_not_called()

    def test_changed_target_invalidates_otherwise_successful_run(self):
        self.tool("maestro", FAKE_MAESTRO)
        config, env = tools.target(None)
        with patch.object(
            tools, "target", side_effect=[(config, env), ({**config, "instance": "replacement"}, env)]
        ):
            result = self.command("maestro", "--android", "--flow", str(self.flow), status=3)
        self.assertEqual(result["code"], "INSTANCE_CHANGED")

    def test_zero_exit_does_not_prove_test_execution(self):
        report = self.root / "report.xml"
        self.raises("REPORT_MISSING", tools.results, report)
        for body, code in (
            ("<testsuite/>", "NO_TESTS"),
            ("<testsuite><testcase><skipped/></testcase></testsuite>", "NO_TESTS"),
            ("<testsuite><testcase><failure/></testcase></testsuite>", "TEST_FAILED"),
            ("<invalid", "INVALID_REPORT"),
        ):
            report.write_text(body)
            self.raises(code, tools.results, report)

    def test_runner_fails_and_times_out(self):
        self.raises(
            "RUNNER_FAILED",
            tools.execute,
            [sys.executable, "-c", "raise SystemExit(4)"],
            self.root,
            tools.environment(),
            self.root / "error",
            3,
        )
        self.raises(
            "TEST_TIMEOUT",
            tools.execute,
            [sys.executable, "-c", "import time;time.sleep(10)"],
            self.root,
            tools.environment(),
            self.root / "timeout",
            0.1,
        )

    def test_capability_override_and_unbound_sessions_are_refused(self):
        caps = {"appium:udid": "target", "appium:noReset": True}
        for changed in (
            {"appium:udid": "another"},
            {"appium:noReset": 1},
            {"appium:options": {"udid": "another"}},
            {"appium:app": "/private.apk"},
        ):
            raw = encode({"capabilities": {"firstMatch": [changed]}})
            self.raises("INVALID_ARGUMENT", tools.fixed_session, raw, caps)
        with (
            self.assertRaisesRegex(tools.Failure, "No Appium session"),
            tools.session_gate("http://127.0.0.1:1/test", caps, 1),
        ):
            pass

    @unittest.skipUnless(shutil.which("node"), "node:test not installed")
    def test_real_node_runner_against_fake_appium(self):
        self.tool("appium", FAKE_APPIUM)
        path = self.root / "test.mjs"
        path.write_text(NODE_TEST)
        report = self.command("appium", "--android", "--test", str(path))
        self.assertEqual((report["phase"], report["tests"]), ("verified", 1))
