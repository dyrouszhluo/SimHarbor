import base64
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from simharbor import android_mcp
from simharbor.errors import Failure


def request(method, **params):
    return {"jsonrpc": "2.0", "method": method, "params": params}


def call(name, **params):
    return request("tools/call", name="android_" + name, arguments=params)


class AndroidMCPTests(unittest.TestCase):
    def setUp(self):
        self.console = Mock()
        self.console.status.return_value = {
            "state": "booted",
            "package": "dev.example",
            "serial": "emulator-5620",
        }

    def exchange(self, *requests, read_only=False):
        wire = "".join(json.dumps({**row, "id": i}) + "\n" for i, row in enumerate(requests))
        out = io.StringIO()
        android_mcp.serve(self.console, read_only, io.BytesIO(wire.encode()), out)
        replies = list(map(json.loads, out.getvalue().splitlines()))
        self.assertEqual([row["id"] for row in replies], list(range(len(requests))))
        return replies

    def test_read_only_session_hides_and_refuses_all_writes(self):
        init, listing, discover, denied = self.exchange(
            request("initialize", protocolVersion="2025-06-18"),
            request("tools/list"),
            call("discover"),
            call("run"),
            read_only=True,
        )
        self.assertEqual(init["result"]["serverInfo"]["name"], "simharbor-android")
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        tools = listing["result"]["tools"]
        self.assertEqual(set(discover["result"]["structuredContent"]["tools"]), {x["name"] for x in tools})
        self.assertEqual(
            {x["name"] for x in tools},
            {
                "android_discover",
                "android_status",
                "android_tree",
                "android_screenshot",
                "android_logs",
                "android_wait",
                "android_app_status",
                "android_perf",
            },
        )
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))
        self.assertEqual(denied["error"]["code"], -32602)
        self.console.action.assert_not_called()

    def test_apk_session_hides_gradle_flows_and_host_only_actions(self):
        self.console.apk_only = True
        (listing,) = self.exchange(request("tools/list"))
        tools = {item["name"] for item in listing["result"]["tools"]}
        for op in ("build", "test", "verify", "install", "file", "tunnel", "permission", "record", "battery"):
            self.assertNotIn("android_" + op, tools)
        for op in ("run", "perf", "terminate", "open_url", "wait", "location", "type", "network"):
            self.assertIn("android_" + op, tools)

    def test_device_operations_remain_scoped_and_validate_before_touching_device(self):
        device = Mock(state={"package": "dev.example"})
        self.console._device.side_effect = lambda: contextlib.nullcontext(device)
        for row in (
            call("wait", gone=True),
            call("type", label="name", text="x;other"),
            call("location", latitude=90),
            call("network", profile="shell"),
            call("open_url", url="file:///private/key"),
            call("terminate", package="other.app"),
        ):
            (reply,) = self.exchange(row)
            self.assertTrue(reply["result"]["isError"])
        device.command.assert_not_called()
        device.command.return_value = "OK"
        (fix,) = self.exchange(call("location", latitude=12, longitude=25))
        self.assertFalse(fix["result"]["isError"])
        device.command.assert_called_once_with("emu", "geo", "fix", "25.0000000", "12.0000000")

    def test_image_is_standard_png_block(self):
        png = b"\x89PNG\r\n\x1a\n"
        self.console.screen.return_value = png
        (reply,) = self.exchange(call("screenshot"))
        image = reply["result"]["content"][1]
        self.assertEqual(image["type"], "image")
        self.assertEqual(image["mimeType"], "image/png")
        self.assertEqual(base64.b64decode(image["data"], validate=True), png)

    def test_not_a_general_rpc_or_filesystem_interface(self):
        for op in ("shell", "pull", "media", "debug", "up", "down", "patch", "edit"):
            (denied,) = self.exchange(call(op))
            self.assertEqual(denied["error"]["code"], -32602)
        for row in (
            call("run", project="/elsewhere"),
            call("verify", file="bad.json"),
            call("test", args=["--init-script", "inject.gradle"]),
            call("build", package="other.app"),
            call("tap", label="Save", target="other"),
            call("tap"),
            call("point", x=True, y=7),
            call("swipe", x1=1, y1=2, x2=3, y2=4, duration=5001),
            call("logs", lines=1001),
            call("screenshot", out="/etc/passwd"),
            call("status", serial="emulator-5554"),
        ):
            (reply,) = self.exchange(row)
            self.assertTrue(reply["result"]["isError"])
        self.assertEqual(self.console.mock_calls, [])

    def test_verified_summary_omits_paths(self):
        self.console.action.return_value = {
            "phase": "verified",
            "steps": [{"path": "/private/host.png"}],
            "assertions": 1,
            "report": "/private/report.json",
        }
        (result,) = self.exchange(call("verify"))
        self.assertNotIn("/private", json.dumps(result))
        self.assertEqual(
            result["result"]["structuredContent"], {"phase": "verified", "assertions": 1, "steps": 1}
        )
        self.console.action.assert_called_once_with("verify", {})

    def test_failed_verdict_does_not_export_provider_details(self):
        self.console.action.side_effect = Failure(
            "COMMAND_FAILED",
            "/host/bin/gradle",
            4,
            detail="private",
            report={"phase": "blocked", "assertions": 0, "steps": []},
        )
        (result,) = self.exchange(call("verify"))
        self.assertNotIn("/host", json.dumps(result))
        self.assertNotIn("private", json.dumps(result))
        self.assertTrue(result["result"]["isError"])
        self.assertEqual(result["result"]["structuredContent"]["error"]["phase"], "blocked")

    def test_selector_and_build_recheck_pinned_console(self):
        device = object()
        self.console._device.side_effect = lambda: contextlib.nullcontext(device)
        with (
            patch("simharbor.android.interact", return_value={"element": {}}) as tap,
            patch("simharbor.android.build", return_value={"sha256": "abc", "apk": "/private.apk"}) as build,
        ):
            _, result = self.exchange(call("tap", target="save"), call("build"))
        tap.assert_called_once_with(device, "ui.tap", {"target": "save"})
        build.assert_called_once_with(device)
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(self.console._device.call_count, 2)

    def test_stdio_no_instance_fails_on_stderr_only(self):
        with tempfile.TemporaryDirectory() as temp:
            process = subprocess.run(
                [str(Path(__file__).resolve().parents[1] / "harbor"), "android", "mcp"],
                env={**os.environ, "SIMHARBOR_HOME": temp},
                capture_output=True,
                timeout=10,
            )
        self.assertEqual(process.returncode, 3)
        self.assertEqual(process.stdout, b"")
        self.assertIn(b"android up", process.stderr)

    def test_cli_read_only_eof_has_no_extra_cli_envelope(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "android"
            name = "harbor_0000000000000001"
            (root / name).mkdir(parents=True)
            (root / name / ".owner").write_text(name)
            state = {"avd": name, "project": temp, "package": "dev.example", "port": 5680, "serverPort": 51000}
            (root / "device.json").write_text(json.dumps(state))
            process = subprocess.run(
                [str(Path(__file__).resolve().parents[1] / "harbor"), "android", "mcp", "--read-only"],
                env={**os.environ, "SIMHARBOR_HOME": temp},
                input=json.dumps({"id": 5, **call("status")}) + "\n",
                text=True,
                capture_output=True,
                timeout=10,
            )
        self.assertEqual(process.returncode, 0)
        self.assertEqual(process.stderr, "")
        result = json.loads(process.stdout)
        self.assertEqual(result["id"], 5)
        self.assertEqual(result["result"]["structuredContent"]["state"], "stopped")
