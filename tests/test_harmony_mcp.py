"""Harmony MCP wire tests. No device discovery or genuine SDK tools."""

import argparse
import base64
import contextlib
import io
import json
import os
import sys
import zipfile
from unittest.mock import Mock, patch

from simharbor import harmony, harmony_mcp
from simharbor.common import write_json
from simharbor.errors import Failure
from tests.base import Case


def call(op, **arguments):
    return {"method": "tools/call", "params": {"name": "harmony_" + op, "arguments": arguments}}


class HarmonyMCPTests(Case):
    def setUp(self):
        super().setUp()
        self.device = Mock(target="TEST001", bundle="io.demo.stage")
        self.device.status.return_value = {"bundle": self.device.bundle, "foreground": True}

    def exchange(self, *requests, session=None, **options):
        session = session or harmony_mcp.Session(self.device, **options)
        wire = "".join(
            json.dumps({"jsonrpc": "2.0", "id": i, **request}) + "\n" for i, request in enumerate(requests)
        )
        output = io.StringIO()
        harmony_mcp.serve(session, io.BytesIO(wire.encode()), output)
        replies = [json.loads(row) for row in output.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], list(range(len(requests))))
        return replies

    def test_read_only_discovery_hides_and_denies_writes(self):
        initialized, listing, bound, *denied = self.exchange(
            {"method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"method": "tools/list"},
            call("discover"),
            call("tap", label="Save"),
            call("swipe"),
            call("launch"),
            call("install"),
            call("verify"),
            call("stop"),
            read_only=True,
        )
        self.assertEqual(initialized["result"]["serverInfo"]["name"], "simharbor-harmony")
        tools = listing["result"]["tools"]
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))
        info = bound["result"]["structuredContent"]
        self.assertEqual(set(info["tools"]), {t["name"] for t in tools})
        self.assertEqual(
            set(info["tools"]),
            {"harmony_" + op for op in ("discover", "status", "screenshot", "tree", "logs", "wait")},
        )
        self.assertEqual(info["target"], "TEST001")
        self.assertTrue(all(result["error"]["code"] == -32602 for result in denied))
        self.assertFalse(self.device.mock_calls)

    def test_no_remote_grants_commands_or_paths(self):
        denied = self.exchange(
            *(call(op) for op in ("shell", "build", "install", "verify", "open_url", "targets", "pull"))
        )
        self.assertTrue(all(reply["error"]["code"] == -32602 for reply in denied))
        rejected = self.exchange(
            call("status", target="alternate"),
            call("tree", bundle="org.other.app"),
            call("screenshot", out="/tmp/host"),
            call("launch", ability="Other"),
            call("logs", lines=501),
            call("point", x=True, y=4),
            call("tap"),
            call("tap", target="save", label="Save"),
            call("type", label="Go", text="a" * 201),
            call("swipe", x1=4, y1=2, x2=1, y2=2, velocity=1),
        )
        self.assertTrue(all(x["result"]["isError"] for x in rejected))
        self.assertFalse(self.device.mock_calls)

    def test_screenshot_is_a_standard_image_without_a_host_path(self):
        png = b"fixture PNG"
        self.device.screen.return_value = png, {"width": 120, "height": 250}
        result = self.exchange(call("screenshot"), read_only=True)[0]["result"]
        image = result["content"][1]
        self.assertEqual(image["mimeType"], "image/png")
        self.assertEqual(base64.b64decode(image["data"], validate=True), png)
        self.assertEqual(result["structuredContent"]["width"], 120)
        self.assertNotIn("path", result["structuredContent"])

    def test_gestures_and_wait_use_bound_device(self):
        self.device.tap.return_value = self.device.swipe.return_value = {"sent": True}
        self.device.interact.return_value = {"matched": True}
        replies = self.exchange(
            call("point", x=90, y=240),
            call("swipe", x1=28, y1=90, x2=200, y2=90),
            call("wait", target="save", label="Save"),
        )
        self.assertTrue(all(not result["result"]["isError"] for result in replies))
        self.device.tap.assert_called_once_with(x=90, y=240)
        self.device.swipe.assert_called_once_with(x1=28, y1=90, x2=200, y2=90)
        self.device.interact.assert_called_once_with("ui.wait", {"target": "save", "label": "Save"})

    def test_incompatible_grants_fail_before_reading_artifacts(self):
        for options in (
            {"read_only": True, "hap": "app.hap"},
            {"read_only": True, "flow": "file.json"},
            {"replace": True},
            {"allow_unsigned_emulator": True},
        ):
            self.raises("INVALID_ARGUMENT", harmony_mcp.Session, self.device, **options)
        self.assertFalse(self.device.mock_calls)

    def test_modified_hap_and_flow_are_blocked_before_device_access(self):
        with patch.dict(os.environ, HDC=sys.executable):
            device = harmony.Device(self.device.target, self.device.bundle)
        hap = self.root / "app.hap"
        flow = self.root / "flow.json"
        step = {"op": "ui.wait", "args": {"target": "welcome"}}
        write_json(flow, {"steps": [step]})

        def package(version):
            with zipfile.ZipFile(hap, "w") as z:
                z.writestr(
                    "module.json",
                    json.dumps(
                        {
                            "app": {"bundleName": device.bundle, "versionCode": version},
                            "module": {"name": "entry"},
                        }
                    ),
                )

        package(1)
        session = harmony_mcp.Session(device, hap=hap, flow=flow)
        package(2)
        write_json(flow, {"steps": [{"op": "app.launch", "args": {}}, step]})
        with patch.object(device, "_command") as execute:
            install, verify = self.exchange(call("install"), call("verify"), session=session)
            execute.assert_not_called()
        self.assertEqual(install["result"]["structuredContent"]["error"]["code"], "HAP_CHANGED")
        self.assertEqual(verify["result"]["structuredContent"]["error"]["code"], "FLOW_CHANGED")
        self.assertNotIn(str(self.root), json.dumps([install, verify]))

    def test_explicit_grants_pin_digests_and_omit_diagnostics(self):
        self.device.read_flow.return_value = ([], "flow-digest")
        self.device.read_hap.return_value = (b"", {"sha256": "hap-digest"})
        self.device.install.return_value = {"installed": True}
        report = {"phase": "blocked", "steps": [{"path": "/private/shot.png"}], "assertions": 0}
        self.device.verify.side_effect = [
            {"phase": "verified", "steps": [{}], "report": "/private/report.json", "assertions": 1},
            Failure("COMMAND_FAILED", "/private/hdc", 3, report=report),
        ]
        installed, verified, blocked, *denied = self.exchange(
            call("install"),
            call("verify"),
            call("verify"),
            call("verify", path="/private/new.json"),
            call("install", replace=True),
            hap="/private/app.hap",
            flow="/private/flow.json",
        )
        self.assertFalse(installed["result"]["isError"])
        self.device.install.assert_called_once_with(
            "/private/app.hap", False, allow_unsigned_emulator=False, expected_sha256="hap-digest"
        )
        self.device.verify.assert_called_with("/private/flow.json", expected_sha256="flow-digest")
        self.assertEqual(
            verified["result"]["structuredContent"], {"phase": "verified", "steps": 1, "assertions": 1}
        )
        self.assertEqual(blocked["result"]["structuredContent"]["error"]["phase"], "blocked")
        self.assertTrue(all(reply["result"]["isError"] for reply in denied))
        self.assertNotIn("/private", json.dumps([installed, verified, blocked, *denied]))

    def test_missing_target_only_reports_on_stderr(self):
        parser = argparse.ArgumentParser()
        harmony.register(parser.add_subparsers())
        args = parser.parse_args(
            ["harmony", "mcp", "--target", "TEST001", "--bundle", "io.demo.stage", "--read-only"]
        )
        err = io.StringIO()
        out = io.StringIO()
        with (
            patch.dict(os.environ, HDC=str(self.root / "missing")),
            contextlib.redirect_stderr(err),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(harmony.handle(args), 3)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("TOOL_MISSING", err.getvalue())
