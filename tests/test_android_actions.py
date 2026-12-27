"""Exercise Android host boundaries and evidence without touching SDK tools."""

import hashlib
import os
from pathlib import Path
from unittest.mock import Mock, call, patch

from simharbor import android, android_apk, android_files, android_record
from simharbor import android_actions as actions
from simharbor.android_device import Device
from simharbor.cli import parser
from simharbor.common import write_json
from simharbor.errors import Failure
from tests.base import Case


class ActionTests(Case):
    def setUp(self):
        super().setUp()
        self.device = Device()
        self.package = "dev.example.probe"
        self.device.state = {
            "project": str(self.root),
            "package": self.package,
            "avd": "harbor_1234567890abcdef",
            "port": 5680,
            "serverPort": 51902,
        }
        self.device.base.mkdir()
        self.command = self.device.command = Mock()

    def test_apk_id_and_content_must_match_before_any_install(self):
        apk = self.root / "demo.apk"
        apk.write_bytes(b"initial")
        self.device.state.update(project=str(apk), apkDigest=hashlib.sha256(apk.read_bytes()).hexdigest())
        with patch("simharbor.android_apk.run", return_value="package: name='other.app'") as aapt:
            self.raises("PACKAGE_MISMATCH", android_apk.install, self.device)
            aapt.return_value = f"package: name='{self.package}'"
            apk.write_bytes(b"changed")
            self.raises("APK_CHANGED", android_apk.install, self.device)
            self.command.assert_not_called()
            apk.write_bytes(b"initial")
            self.command.return_value = "Performing Streamed Install\nSuccess"
            self.assertTrue(android_apk.install(self.device)["installed"])
            stage = self.command.call_args.args[-1]
            self.assertNotEqual(stage, apk)
            self.assertFalse(stage.exists())
            self.raises("NO_PROJECT", android.build, self.device)
            self.command.return_value = "unexpected receipt"
            self.raises("INSTALL_UNCONFIRMED", android_apk.install, self.device)

    def test_rebinding_project_module_or_apk_requires_a_fresh_home(self):
        (self.root / "mobile").mkdir()
        (self.root / "mobile/build.gradle.kts").touch()
        self.raises("ALREADY_EXISTS", self.device.create, self.root, self.package, module="mobile")
        self.raises("ALREADY_EXISTS", self.device.create, self.root, self.package, apk_digest="f" * 64)
        self.raises("INVALID_ARGUMENT", self.device.create, self.root, self.package, module="../mobile")
        args = parser().parse_args(["android", "up", "--apk", "a.apk", "--package", self.package])
        self.assertIsNone(args.project)
        self.assertEqual(args.apk, "a.apk")

    def test_offline_gradle_module_requires_explicit_mirror(self):
        self.device.state["module"] = "mobile"
        apk = self.root / "mobile/build/outputs/apk/debug/mobile-debug.apk"
        apk.parent.mkdir(parents=True)
        apk.write_bytes(b"debug")
        with (
            patch.dict(os.environ, SIMHARBOR_MOBILE_TOOLS=str(self.root / "tools")),
            patch.object(android, "run") as gradle,
            patch.object(android_apk, "inspect"),
        ):
            self.raises("OFFLINE_MISSING", android.build, self.device, offline=True)
            gradle.assert_not_called()
            (self.root / "tools/android/offline-maven").mkdir(parents=True)
            self.device.state["touchrig"] = True
            self.assertEqual(android.build(self.device, offline=True)["task"], ":mobile:assembleDebug")
            args = gradle.call_args.args[0]
            self.assertIn("--offline", args)
            self.assertIn(f"-Dsimharbor.mavenDir={self.root / 'tools/android/offline-maven'}", args)
            repo = Path(android.__file__).resolve().parents[1]
            self.assertIn(repo / "deploy/android-offline.gradle", args)
            self.assertIn(f"-Psimharbor.touchrigSdk={repo / 'vendor/touchrig/providers/android-runtime'}", args)

    def test_link_stays_in_the_registered_package_and_is_shell_quoted(self):
        for link in (
            "file:///etc/passwd",
            "content://other/data",
            "intent://authority",
            "http://x;id",
            "app://a/$(id)",
            "https://user:token@other",
        ):
            self.raises("INVALID_ARGUMENT", actions.execute, self.device, "open_url", {"url": link})
        self.command.assert_not_called()
        self.command.return_value = "other.app/.Main"
        args = {"url": "example://host/?id=1&key=2"}
        self.raises("LINK_UNHANDLED", actions.execute, self.device, "open_url", args)
        self.assertEqual(self.command.call_count, 1)
        self.command.side_effect = [
            self.package + "/.Main",
            "Status: ok",
            "mCurrentFocus=Window{ab u0 dev.example.probe/.Main}",
        ]
        self.assertTrue(actions.execute(self.device, "open_url", args)["opened"])
        self.assertEqual(
            self.command.call_args_list[-2].args[-3:], ("'example://host/?id=1&key=2'", "-p", self.package)
        )

    def test_declared_permissions_are_checked_again_after_writing(self):
        self.command.side_effect = [
            "package:" + self.package,
            "PID RSS NAME\n11 128 dev.example.probe\n12 640 dev.example.probeX",
            "android.permission.CAMERA: granted=false, flags=[]",
        ]
        status = actions.app_status(self.device)
        self.assertEqual(status["processes"], [{"pid": 11, "rssKiB": 128}])
        self.command.reset_mock(side_effect=True)
        with patch.object(actions, "app_status", return_value=status):
            self.raises("PERMISSION_UNAVAILABLE", actions.permission, self.device, "grant", "photos")
            self.command.assert_not_called()
            self.raises("PERMISSION_UNCONFIRMED", actions.permission, self.device, "grant", "camera")
            self.command.assert_called_once_with(
                "shell", "pm", "grant", "--user", "0", self.package, "android.permission.CAMERA"
            )

    def test_terminate_verifies_exit_and_never_changes_another_package(self):
        with patch.object(actions, "app_status", return_value={"installed": True, "running": True}):
            self.raises("STOP_FAILED", actions.execute, self.device, "terminate", {})
        self.command.assert_called_once_with("shell", "am", "force-stop", "--user", "0", self.package)

    def test_location_uses_longitude_first_and_requires_an_acknowledgment(self):
        self.raises("INVALID_ARGUMENT", actions.execute, self.device, "location", {"latitude": 1})
        self.raises(
            "INVALID_ARGUMENT",
            actions.execute,
            self.device,
            "location",
            {"latitude": float("nan"), "longitude": 0},
        )
        self.command.assert_not_called()
        self.command.return_value = "KO: bad parameter"
        self.raises(
            "EMULATOR_UNCONFIRMED", actions.execute, self.device, "location", {"latitude": 37, "longitude": -122}
        )
        self.command.assert_called_once_with("emu", "geo", "fix", "-122.0000000", "37.0000000")

    def test_network_and_battery_read_back(self):
        self.command.side_effect = [
            "OK",
            "OK",
            "download speed: 100 bits/s\nupload speed: 200 bits/s\nminimum latency: 10 ms\nmaximum latency: 20 ms\nOK",
        ]
        self.assertEqual(
            actions.execute(self.device, "network", {"profile": "edge"}),
            {"downBps": 100, "upBps": 200, "minDelayMs": 10, "maxDelayMs": 20},
        )
        self.command.side_effect = ["", "", "level: 50"]
        self.raises("BATTERY_UNCONFIRMED", actions.battery, self.device, "set", 15)

    def test_reverse_never_overwrites_or_deletes_foreign_mappings(self):
        for port in (22, 5037, 5680, 5681, 51902, 65536):
            self.raises("INVALID_ARGUMENT", actions.tunnel, self.device, "add", port, 8080)
        self.command.assert_not_called()
        row = "UsbFfs tcp:8080 tcp:8000"
        self.command.return_value = row
        self.raises("PORT_BUSY", actions.tunnel, self.device, "add", 8080, 8000)
        self.raises("UNOWNED_TUNNEL", actions.tunnel, self.device, "remove", 8080)
        self.assertEqual(self.command.call_args_list, [call("reverse", "--list")] * 2)
        self.command.side_effect = ["", "", row, row.replace("8000", "9000"), row, "", ""]
        self.assertTrue(actions.tunnel(self.device, "add", 8080, 8000)["active"])
        self.raises("UNOWNED_TUNNEL", actions.tunnel, self.device, "remove", 8080)
        self.assertFalse(actions.tunnel(self.device, "remove", 8080)["active"])

    def test_perf_requires_a_stable_process_and_uses_current_not_legacy_jank(self):
        sample = "11 15.0 200 dev.example.probe\n11 20.0 240 dev.example.probe"
        output = [
            "11",
            sample,
            "TOTAL PSS: 160 TOTAL RSS: 240",
            "Total frames rendered: 50\nJanky frames: 4\nJanky frames (legacy): 30\n90th percentile: 23ms",
        ]
        self.command.side_effect = [*output, "12", *output, "11"]
        self.raises("PROCESS_CHANGED", actions.perf, self.device)
        result = actions.perf(self.device)
        self.assertEqual(result["cpuPercent"], 20)
        self.assertEqual(result["frames"], {"rendered": 50, "janky": 4, "percentileMs": {"90": 23}})

    def test_no_file_traversal_or_overwrite(self):
        target = self.root / "existing.txt"
        target.write_bytes(b"saved")
        for name in ("../file", "x/y", "x;rm", "/file", "-f"):
            self.raises("INVALID_ARGUMENT", android_files.transfer, self.device, name, source=target)
        self.command.assert_not_called()
        self.command.side_effect = ["10112", "", "directory", "exists"]
        self.raises("OUTPUT_EXISTS", android_files.transfer, self.device, "test", source=target)
        self.command.side_effect = [
            "10112",
            "directory",
            "regular file:2",
            b"ok",
            hashlib.sha256(b"ok").hexdigest(),
        ]
        self.raises("OUTPUT_EXISTS", android_files.transfer, self.device, "test", out=target)
        self.assertEqual(target.read_bytes(), b"saved")

    def test_staging_is_removed_without_publishing_corrupt_bytes(self):
        local = self.root / "test.txt"
        local.write_text("hello")
        temp = "files/.harbor.aaaaaa1234"
        self.command.side_effect = ["10112", "", "directory", None, temp, "", "bad checksum", ""]
        self.raises("FILE_UNCONFIRMED", android_files.transfer, self.device, "test", source=local)
        self.assertEqual(self.command.call_args.args[-3:], ("rm", "-f", temp))
        self.assertFalse(any("mv" in entry.args for entry in self.command.call_args_list))

    def test_record_validates_entire_flow_before_input_and_cleans_up_on_error(self):
        path = self.root / "steps.json"
        write_json(
            path,
            {
                "steps": [
                    {"op": "app.terminate"},
                    {"op": "app.url", "args": {"url": "file:///private"}},
                    {"op": "ui.wait", "args": {"label": "Hello"}},
                ]
            },
        )
        self.raises("INVALID_ARGUMENT", android_record.record, self.device, 2, flow=path)
        self.command.assert_not_called()
        with patch.object(android, "foreground"):
            self.command.side_effect = [Failure("CAPTURE_FAILED", "recording failed"), ""]
            self.raises("CAPTURE_FAILED", android_record.record, self.device, 2)
        self.assertEqual(self.command.call_args.args[:3], ("shell", "rm", "-f"))
        self.assertEqual(self.command.call_args.args[-1], self.command.call_args_list[0].args[-1])
