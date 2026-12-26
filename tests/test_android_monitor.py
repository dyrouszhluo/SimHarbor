"""Host-only Android monitoring, log retention and signed update boundaries."""

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock, patch

from simharbor import android, android_actions, android_apk, android_monitor
from simharbor.android_device import Device
from simharbor.cli import parser
from simharbor.common import write_json
from simharbor.errors import Failure
from tests.base import Case

PACKAGE = "dev.example.probe"
BASE = "/data/app/~~AbC_+-efg==/dev.example.probe-ab=+/base.apk"


class MonitorTests(Case):
    def setUp(self):
        super().setUp()
        self.apk = self.root / "input.apk"
        self.apk.write_bytes(b"initial")
        self.initial = hashlib.sha256(b"initial").hexdigest()
        self.device = Device()
        self.device.state = {
            "avd": "harbor_1234567890abcdef",
            "package": PACKAGE,
            "project": str(self.apk),
            "apkDigest": self.initial,
            "port": 5680,
            "serverPort": 51902,
            "server": 123,
            "emulator": 124,
        }
        self.device.base.mkdir()
        (self.device.base / ".owner").write_text(self.device.state["avd"])
        write_json(self.device.file, self.device.state)
        self.check = self.mock(Device, "check")
        self.command = self.mock(Device, "command")
        self.aapt = self.mock(android_apk, "run", return_value=f"package: name='{PACKAGE}'")
        self.sleep = self.mock(android_monitor.time, "sleep")

    def mock(self, obj, key, **kwargs):
        item = patch.object(obj, key, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def cli(self, *args):
        return android.handle(parser().parse_args(["android", *args]))

    def rows(self, result):
        return [json.loads(line) for line in Path(result["path"]).read_text().splitlines()]

    def test_memory_reads_both_heap_tables_without_top_or_heap_dump(self):
        self.command.side_effect = [
            "21",
            "Native Heap    12 10 0 5 9 20480 14462 6017\n"
            "Dalvik Heap    32 21 0 8 62436 53883 8553\n"
            "Native Heap: 500\nTOTAL PSS: 7035 TOTAL RSS: 20635",
            "Total frames rendered: 65\nJanky frames: 4\n99th percentile: 44ms",
            "21",
        ]
        result = self.cli("perf", "--memory")
        self.assertIsNone(result["cpuPercent"])
        self.assertEqual(result["frames"]["percentileMs"], {"99": 44})
        self.assertEqual(result["heapKiB"]["Native"], {"allocated": 14462, "size": 20480, "free": 6017})
        self.assertEqual(result["heapKiB"]["Dalvik"]["allocated"], 53883)
        self.assertEqual(
            [call.args[1] for call in self.command.call_args_list], ["pidof", "dumpsys", "dumpsys", "pidof"]
        )

    def test_history_contains_real_samples_and_only_latest_tail(self):
        self.raises("NO_HISTORY", self.cli, "perf", "--since", "5")
        rows = [
            {
                "pid": 42,
                "pssKiB": 4 + i,
                "rssKiB": 7 + i,
                "cpuPercent": (i + 1) * 10,
                "frames": {"rendered": 10 + i * 3, "janky": i},
            }
            for i in range(3)
        ]
        self.mock(android_actions, "perf", side_effect=rows)
        clock = Mock(return_value=0)
        self.mock(
            android_monitor,
            "time",
            monotonic=clock,
            sleep=lambda delay: setattr(clock, "return_value", clock() + delay),
        )
        result = self.cli("perf", "--seconds", "3")
        self.assertEqual(result["samples"], 3)
        self.assertEqual(result["frameDelta"], {"rendered": 6, "janky": 2})
        self.assertEqual(result["meanCpuPercent"], 20)
        self.assertEqual([r["elapsedMs"] for r in self.rows(result)], [0, 1000, 2000])
        self.assertEqual(json.loads(Path(result["report"]).read_text()), result)
        latest = self.cli("perf", "--since", "2")
        self.assertEqual(latest["meanCpuPercent"], 25)
        self.assertEqual(latest["maxRssKiB"], 9)
        self.assertEqual(latest["samples"], 2)
        rows[-1]["frames"]["rendered"] = 1
        self.assertIsNone(
            android_monitor.summary([dict(row, elapsedMs=i) for i, row in enumerate(rows)])["frameDelta"]
        )

    def test_replaced_instance_stops_observation(self):
        other = Mock(state={**self.device.state, "avd": "harbor_abcdef1234567890"})
        self.mock(android_monitor, "Device", side_effect=[self.device, other])
        error = self.raises("INSTANCE_CHANGED", self.cli, "perf", "--seconds", "3")
        self.command.assert_not_called()
        self.assertEqual(json.loads(Path(error.details["report"]).read_text())["state"], "failed")

    def test_require_explicit_logging_and_bounded_duration(self):
        for args in (
            ("sync", "--apk", str(self.apk), "--watch", "0"),
            ("logs", "--seconds", "2"),
            ("logs", "--save", "--lines", "0"),
            ("perf", "--seconds", "601"),
        ):
            self.raises("INVALID_ARGUMENT", self.cli, *args)
        self.check.assert_not_called()
        self.command.assert_not_called()

    def test_saved_log_uses_pid_and_uid_and_deduplicates_tail(self):
        pid = "201"
        uid = "10125"
        selected = "UID NAME\n" + uid + " " + PACKAGE
        stable = [pid, f"package:{PACKAGE} uid:{uid}", selected]
        self.command.side_effect = [
            *stable,
            "--------- beginning of main\na\nb\nb",
            selected,
            *stable,
            "b\nb\nc",
            selected,
        ]
        data = self.cli("logcat", "--save", "--seconds", "2")
        self.assertEqual(data["lines"], 4)
        self.assertEqual(json.loads(Path(data["report"]).read_text())["lines"], 4)
        self.assertEqual([r["lines"] for r in self.rows(data)], [["a", "b", "b"], ["c"]])
        for command in [c.args for c in self.command.call_args_list if c.args[0] == "logcat"]:
            self.assertIn("--uid=" + uid, command)
            self.assertIn("--pid=" + pid, command)

    def test_log_rejects_unrelated_uid_and_app_restart(self):
        self.command.side_effect = ["20", f"package:{PACKAGE}.other uid:10125"]
        self.raises("UID_UNAVAILABLE", self.cli, "logs", "--save")
        self.assertFalse(any(c.args[0] == "logcat" for c in self.command.call_args_list))
        self.command.side_effect = [
            "20",
            f"package:{PACKAGE} uid:10125",
            "10125 " + PACKAGE,
            "private",
            "10126 other",
        ]
        error = self.raises("PROCESS_CHANGED", self.cli, "logs", "--save")
        report = json.loads(Path(error.details["report"]).read_text())
        self.assertEqual(self.rows(report), [])

    def test_watch_reinstalls_new_bytes_once_and_refreshes_only_original_pin(self):
        updated = hashlib.sha256(b"changed").hexdigest()

        def on_tick(delay):
            if delay > 0.5:
                self.apk.write_bytes(b"changed")
                self.sleep.side_effect = None

        self.sleep.side_effect = on_tick
        self.command.side_effect = [
            "package:" + BASE,
            self.initial + "  " + BASE,
            "package:" + BASE,
            self.initial + "  " + BASE,
            "Success",
            "package:" + BASE,
            updated + "  " + BASE,
        ]
        launch = self.mock(android, "launch")
        data = self.cli("sync", "--apk", str(self.apk), "--watch", "3", "--launch")
        self.assertEqual([row["installed"] for row in self.rows(data)], [False, True])
        self.assertEqual(data["updates"], 1)
        self.assertEqual(Device().state["apkDigest"], updated)
        launch.assert_called_once()
        install = [call.args for call in self.command.call_args_list if call.args[0] == "install"]
        self.assertEqual(len(install), 1)
        self.assertEqual(install[0][:3], ("install", "-r", "-t"))
        self.assertNotEqual(install[0][-1], self.apk)
        self.assertFalse(install[0][-1].exists())

    def test_no_install_on_source_substitution_or_wrong_package(self):
        alternate = self.root / "other.apk"
        alternate.write_bytes(b"new")
        self.raises("APK_PATH_CHANGED", self.cli, "sync", "--apk", str(alternate))
        self.aapt.return_value = "package: name='other.example.app'"
        self.raises("PACKAGE_MISMATCH", self.cli, "sync", "--apk", str(self.apk))
        self.apk.unlink()
        self.apk.symlink_to(alternate)
        self.raises("INVALID_ARGUMENT", self.cli, "sync", "--apk", str(self.apk))
        self.command.assert_not_called()

    def test_only_installed_bound_base_apk_is_eligible(self):
        for remote in (
            "",
            "package:/etc/hosts",
            "package:/data/app/../base.apk",
            "package:" + BASE + "\npackage:/split.apk",
            "package:" + BASE + ";id",
        ):
            self.command.return_value = remote
            self.raises("NO_BASE_APK", self.cli, "sync", "--apk", str(self.apk))
        self.command.side_effect = ["package:" + BASE, "f" * 64 + "  " + BASE]
        self.raises("APK_CHANGED", self.cli, "sync", "--apk", str(self.apk))
        self.assertFalse(any(c.args[0] == "install" for c in self.command.call_args_list))

    def test_no_repin_or_launch_on_signing_or_digest_failure(self):
        self.apk.write_bytes(b"new")
        launch = self.mock(android, "launch")
        before = ["package:" + BASE, self.initial + "  " + BASE]
        self.command.side_effect = [*before, Failure("COMMAND_FAILED", "INSTALL_FAILED_UPDATE_INCOMPATIBLE", 4)]
        self.raises("COMMAND_FAILED", self.cli, "sync", "--apk", str(self.apk), "--launch")
        self.command.side_effect = [*before, "Success", *before]
        self.raises("INSTALL_UNCONFIRMED", self.cli, "sync", "--apk", str(self.apk), "--launch")
        self.assertEqual(Device().state["apkDigest"], self.initial)
        self.assertFalse(any(c.args[0] == "uninstall" for c in self.command.call_args_list))
        launch.assert_not_called()

    def test_update_pin_and_receipt_survive_a_late_launch_failure(self):
        self.apk.write_bytes(b"changed")
        updated = hashlib.sha256(self.apk.read_bytes()).hexdigest()
        self.command.side_effect = [
            "package:" + BASE,
            self.initial + "  " + BASE,
            "Success",
            "package:" + BASE,
            updated + "  " + BASE,
        ]
        self.mock(android, "launch", side_effect=Failure("LAUNCH_FAILED", "No launcher", 3))
        error = self.raises("LAUNCH_FAILED", self.cli, "sync", "--apk", str(self.apk), "--launch")
        report = json.loads(Path(error.details["report"]).read_text())
        self.assertEqual((report["state"], report["installed"], report["sha256"]), ("failed", True, updated))
        self.assertEqual(Device().state["apkDigest"], updated)

    def test_partial_perf_capture_keeps_evidence_without_replacing_history(self):
        row = {"pid": 42, "pssKiB": 4, "rssKiB": 7, "cpuPercent": 50, "frames": None}
        self.mock(android_actions, "perf", side_effect=[row, {**row, "pid": 43}])
        error = self.raises("PROCESS_CHANGED", self.cli, "perf", "--seconds", "2")
        report = json.loads(Path(error.details["report"]).read_text())
        self.assertEqual([r["pid"] for r in self.rows(report)], [42])
        self.assertEqual(report["state"], "failed")
        self.raises("NO_HISTORY", self.cli, "perf", "--since", "1")
