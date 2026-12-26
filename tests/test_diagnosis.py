import json
import plistlib
import time
from datetime import datetime, timezone
from unittest.mock import patch

from simharbor import interactions, runtime
from simharbor.common import mkdir
from simharbor.errors import Failure
from simharbor.touchrig.app_exit import Launch
from tests.base import Case


class DiagnosisTests(Case):
    def setUp(self):
        super().setUp()
        self.app = mkdir(self.root / "Demo.app")
        self.bundle = "dev.test.Harbor"
        (self.app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleExecutable": "Demo", "CFBundleIdentifier": self.bundle})
        )
        self.ips = self.root / "Demo-2026.ips"
        start = time.time() - 0.4
        self.launch = Launch(self.app, self.bundle, self.state["udid"], start, 123)
        stamp = datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f %z")
        self.report = {
            "procName": "Demo",
            "pid": 123,
            "bundleInfo": {"CFBundleIdentifier": self.bundle},
            "procPath": f"/Devices/{self.state['udid']}/data/Containers/Bundle/Application/ID/Demo.app/Demo",
            "procLaunch": stamp,
            "captureTime": stamp,
            "exception": {"signal": "SIGTRAP", "type": "EXC_BREAKPOINT"},
        }

    def diagnose(self, **changes):
        self.ips.write_text(json.dumps({"bug_type": "309"}) + "\n" + json.dumps({**self.report, **changes}))
        return self.launch.diagnose(directory=self.root, timeout=0)

    def test_matching_process_and_time_yields_a_crash_without_leaking_report(self):
        result = self.diagnose(untrusted="not for agent")
        self.assertEqual(result["code"], "APP_CRASHED")
        self.assertEqual(result["crash"]["signal"], "SIGTRAP")
        self.assertNotIn("not for agent", json.dumps(result))
        self.assertNotIn(self.state["udid"], json.dumps(result))

    def test_mismatched_identity_or_absent_evidence_is_only_an_exit(self):
        for changed in [
            {"procName": "Other"},
            {"pid": 124},
            {"procPath": "/Devices/another/data/Demo.app/Demo"},
            {"procLaunch": "2000-01-01 00:00:00 +0000"},
            {"bundleInfo": {"CFBundleIdentifier": "dev.other"}},
            {"exception": {"signal": "SIGTERM"}},
        ]:
            self.assertEqual(self.diagnose(**changed)["code"], "APP_EXITED")
        self.ips.unlink()
        self.assertEqual(self.launch.diagnose(directory=self.root, timeout=0)["code"], "APP_EXITED")

    def test_dead_target_is_blocked_unless_a_crash_is_confirmed(self):
        self.state["installed"] = {"pid": 123}
        with patch("simharbor.runtime.alive", return_value=False):
            for code, status in [("APP_CRASHED", 1), ("APP_EXITED", 3)]:
                with patch("simharbor.runtime.exit_diagnosis", return_value={"code": code, "message": "stopped"}):
                    exc = self.raises(code, runtime.require_alive, self.state)
                self.assertEqual(exc.exit_code, status)
                self.assertEqual(exc.details["written"], "none")

    def change_photos(self):
        return interactions.interaction(
            self.state, "device.privacy", {"action": "grant", "service": "photos-add"}
        )

    def test_privacy_reports_a_delayed_exit_without_relaunch(self):
        self.state["installed"] = {"bundleId": self.bundle, "pid": 123}
        with (
            patch("simharbor.interactions.sim") as sim,
            patch("simharbor.interactions.time.sleep") as sleep,
            patch("simharbor.runtime.alive", side_effect=[True, False, False]),
            patch("simharbor.runtime.exit_diagnosis", return_value={"code": "APP_EXITED"}),
            patch("simharbor.runtime.launch") as launch,
        ):
            self.assertEqual(
                self.change_photos(), {"ok": True, "appState": "exited", "nextOperation": "app.launch"}
            )
            sleep.assert_called_once()
            launch.assert_not_called()
            sim.assert_called_once_with("privacy", self.state["udid"], "grant", "photos-add", self.bundle)

    def test_privacy_before_launch_reports_stopped(self):
        self.state["installed"] = {"bundleId": self.bundle}
        with patch("simharbor.interactions.sim"):
            self.assertEqual(
                self.change_photos(), {"ok": True, "appState": "stopped", "nextOperation": "app.launch"}
            )

    def test_privacy_reports_running_or_requests_diagnosis(self):
        self.state["installed"] = {"bundleId": self.bundle, "pid": 123}
        with (
            patch("simharbor.interactions.sim"),
            patch("simharbor.interactions.time.sleep"),
            patch("simharbor.runtime.alive", return_value=True),
            patch("simharbor.runtime.process_status") as status,
        ):
            status.return_value = {"state": "running", "pid": 123}
            self.assertEqual(self.change_photos(), {"ok": True, "appState": "running"})
            status.return_value = {"state": "exited", "diagnosis": {"code": "APP_CRASHED"}}
            self.assertEqual(self.change_photos()["nextOperation"], "app.status")

    def test_privacy_success_survives_an_unconfirmed_observation(self):
        self.state["installed"] = {"bundleId": self.bundle}
        with (
            patch("simharbor.interactions.sim") as sim,
            patch("simharbor.runtime.process_status", side_effect=Failure("TARGET_MISMATCH", "hidden details")),
        ):
            result = self.change_photos()
            self.assertTrue(result["ok"])
            self.assertEqual(result["appState"], "unknown")
            self.assertEqual(result["nextOperation"], "app.status")
            self.assertEqual(result["observationError"], {"code": "TARGET_MISMATCH"})
            sim.assert_called_once()

    def test_terminated_app_is_not_silently_relaunched(self):
        self.state["installed"] = {"bundleId": self.bundle}
        self.assertEqual(runtime.process_status(self.state), {"state": "stopped"})
        self.raises("APP_NOT_RUNNING", runtime.require_alive, self.state)
