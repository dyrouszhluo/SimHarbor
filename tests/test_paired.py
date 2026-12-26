"""The sample must reject stale files and distinguish failed assertions from missing infrastructure."""

import runpy
import sys
from pathlib import Path
from unittest.mock import Mock, patch

from examples.Cutleaf.tools import acceptance
from simharbor import host
from simharbor.common import parse_json
from simharbor.errors import Failure
from simharbor.local_console import LocalConsole
from simharbor.session import FULL
from tests.base import Case


class PairedTests(Case):
    def setUp(self):
        super().setUp()
        toolchain = patch.object(acceptance.media_check, "available", return_value=True)
        self.addCleanup(toolchain.stop)
        toolchain.start()
        self.box = Mock(scopes=FULL)
        self.box.state.return_value = {"config": {"source": str(acceptance.SAMPLE / "ios"), "kind": "xcode"}}
        self.box.call.return_value = {"assertions": 1, "artifacts": {}}

    def test_demo_rejects_stale_file_even_when_all_ui_assertions_pass(self):
        suite = acceptance.Acceptance(self.box)
        with (
            patch.object(acceptance, "ios_stamp", return_value=(2, 128, 15)),
            patch.object(acceptance.delivery, "pull") as pull,
        ):
            report = suite.run()
        self.assertEqual(report["phase"], "failed")
        self.assertEqual(report["platforms"]["ios"]["error"], "STALE_MOVIE")
        self.assertEqual(self.box.call.call_count, 3)
        pull.assert_not_called()

    def test_final_verdict_requires_both_outputs(self):
        suite = acceptance.Acceptance(self.box, "dedicated")
        stub = {"sha256": "deadbeef"}

        def assess(path):
            return {"passed": path.parent.name == "ios", "checks": {"duration": path.parent.name == "ios"}}

        with (
            patch.object(suite, "_ios", return_value=stub),
            patch.object(suite, "_android", return_value=stub),
            patch.object(acceptance, "check_movie", side_effect=assess),
        ):
            report = suite.run()
        self.assertEqual(report["phase"], "failed")
        self.assertEqual(report["platforms"]["ios"]["phase"], "verified")
        self.assertEqual(report["platforms"]["android"]["phase"], "failed")
        self.assertEqual(parse_json((suite.directory / "result.json").read_bytes()), report)

    def test_missing_device_is_blocked_while_native_actions_cannot_rewrite_the_suite(self):
        suite = acceptance.Acceptance(self.box)
        local = LocalConsole(self.box, acceptance=suite)
        with patch.object(suite, "_ios", side_effect=Failure("NOT_BOOTED", "Boot first", 3)):
            report = local.call({"op": "acceptance.run", "args": {}})
        self.assertEqual(report["phase"], "blocked")
        status = local.call({"op": "acceptance.status", "args": {}})
        self.assertEqual(status, report)
        self.assertNotIn(str(Path.home()), str(report))
        self.raises("INVALID_ARGUMENT", local.call, {"op": "acceptance.run", "args": {"reference": "chosen.mov"}})
        with suite._run:
            self.raises("BUSY", suite.run)
        plain = LocalConsole(self.box)
        self.raises("UNAVAILABLE", plain.call, {"op": "acceptance.run", "args": {}})

    def test_ios_mode_never_needs_an_android_fixture(self):
        fixtures = self.root / "fixtures"
        (fixtures / "Tests").mkdir(parents=True)
        (fixtures / "Tests/ios-task.json").write_bytes((acceptance.SAMPLE / "Tests/ios-task.json").read_bytes())
        with patch.object(acceptance, "SAMPLE", fixtures):
            self.assertEqual(len(acceptance.Acceptance(self.box).scenarios), 3)
            self.raises("INVALID_FIXTURE", acceptance.Acceptance, self.box, "bound")
            (fixtures / "Tests/ios-task.json").write_text("null")
            self.raises("INVALID_FIXTURE", acceptance.Acceptance, self.box)

    def test_stop_attempts_both_without_loading_project_or_task(self):
        launcher = runpy.run_path(str(host.ROOT / "scripts/cutleaf"))
        device = Mock()
        device.state = {"package": acceptance.BUNDLE, "project": str(acceptance.SAMPLE / "android")}
        main = launcher["main"]
        forbidden = Mock(side_effect=AssertionError("stop must not read a project or a suite"))
        with (
            patch.dict(
                main.__globals__, {"Device": lambda: device, "configure": forbidden, "Acceptance": forbidden}
            ),
            patch.object(sys, "argv", ["cutleaf", "--stop"]),
        ):
            self.sandbox("cutleaf-xcode")
            failure = self.raises("STOP_INCOMPLETE", main)
            self.assertEqual(list(failure.details["devices"]), ["ios"])
            device.down.assert_called_once_with()

    def test_stop_requires_matching_registration_and_pins_identity(self):
        stop = runpy.run_path(str(host.ROOT / "scripts/cutleaf"))["stop_devices"]
        device, manage = Mock(), Mock()
        device.state = {"package": acceptance.BUNDLE, "project": "/other/checkout"}
        from simharbor import devices

        state = self.sandbox("cutleaf-xcode")
        state["config"].update(
            source=str(acceptance.SAMPLE / "ios"), mode="mirror", bundleId=acceptance.BUNDLE, profile="xcode"
        )
        devices.save(state)
        with patch.dict(stop.__globals__, {"Device": lambda: device, "manage": manage}):
            failure = self.raises("STOP_INCOMPLETE", stop, state["name"], "xcode", False)
            self.assertEqual(list(failure.details["devices"]), ["android"])
            device.down.assert_not_called()
            manage.assert_called_once_with(state["name"], "stop", identity=state["id"])
            self.assertEqual(stop(state["name"], "xcode", True), 0)

    def test_finished_project_and_exercise_share_fixtures(self):
        folder = host.ROOT / "examples/Cutleaf"
        for original, copy in (
            ("Tests/ios-task.json", "Tasks/edit.json"),
            ("Tests/CutleafUITests.swift", "Tests/CutleafUITests.swift"),
            ("Media/Coast.mp4", "Resources/Coast.mp4"),
        ):
            self.assertEqual((folder / original).read_bytes(), (folder / "ios" / copy).read_bytes())
