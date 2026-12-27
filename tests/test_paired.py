"""The sample must reject stale files and distinguish failed assertions from missing infrastructure."""

import runpy
import sys
from pathlib import Path
from unittest.mock import Mock, patch

from examples.Cutleaf.tools import acceptance, interchange
from simharbor import devices, host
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


class RoundtripCleanupTests(Case):
    def test_standalone_does_not_remove_replacement_after_interrupted_boot(self):
        with patch.object(sys, "path", sys.path.copy()):
            main = runpy.run_path(str(acceptance.SAMPLE / "tools/roundtrip-ios"))["main"]

        def replaced(name, config, model, *, identity):
            self.replacement = self.sandbox(name)
            self.assertNotEqual(identity, self.replacement["id"])
            raise Failure("BOOT_FAILED", "Interrupted after device replacement.", 3)

        with (
            patch.dict(main.__globals__, configure=Mock(), provision=replaced),
            patch.object(sys, "argv", ["roundtrip-ios", str(self.root / "portrait.mp4")]),
            patch.object(acceptance.media_check, "available", return_value=True),
            patch.object(acceptance.media_check, "check", return_value={"passed": True}),
            patch.object(devices, "verify") as verify,
            patch("tempfile.mkdtemp", return_value=str(self.root / "run")),
            patch("builtins.print"),
        ):
            (self.root / "portrait.mp4").touch()
            self.raises("INSTANCE_CHANGED", main)
            verify.assert_not_called()
            self.assertEqual(devices.load("roundtrip"), self.replacement)


class CrossCheckCleanupTests(Case):
    """Exercise the launcher callbacks using real registries and no native device commands."""

    def setUp(self):
        super().setUp()
        # Fail closed if a wrapper ever bypasses the launcher's mocked globals.
        forbidden = AssertionError("Unit tests cannot provision or stop real devices")
        with (
            patch.object(sys, "path", sys.path.copy()),
            patch("simharbor.android_device.Device", side_effect=forbidden),
            patch("simharbor.session.provision", side_effect=forbidden),
            patch("simharbor.session.manage", side_effect=forbidden),
        ):
            self.main = runpy.run_path(str(host.ROOT / "scripts/cutleaf"))["main"]
        self.device = Mock(state={})
        self.device.create.side_effect = self.create
        self.manage = Mock()
        self.provision = Mock(side_effect=self.register)
        self.name = "cutleaf-xcode"
        self.config = {
            "source": str(acceptance.SAMPLE / "ios"),
            "mode": "mirror",
            "bundleId": acceptance.BUNDLE,
            "profile": "xcode",
        }
        self.suite = Mock()
        self.suite.run.return_value = {"phase": "verified"}

    def create(self, project, package):
        self.device.state = {"avd": "original", "project": str(project), "package": package}

    def register(self, name, config, model, *, identity):
        self.identity = identity
        state = self.sandbox(name)
        state["config"].update(config)
        self.record(state, identity)
        return Mock()

    @staticmethod
    def record(state, identity):
        state.update(id=identity, label=f"SimHarbor-{state['name']}-{identity[:12]}")
        devices.save(state)

    def check(self, flag="--cross-check", *, replacement=None):
        def exercise(ios, avd, directory, report, note):
            self.assertEqual((ios.identity, avd), (self.identity, "original"))
            if replacement == "ios":
                self.record(ios.state(), "f" * 32)
            elif replacement == "android":
                self.device.state["avd"] = "replacement"
            report.update(phase="verified", stage="complete")

        with (
            patch.dict(
                self.main.__globals__,
                Device=lambda: self.device,
                configure=Mock(return_value=self.config),
                Acceptance=Mock(return_value=self.suite),
                doctor=Mock(return_value={"ready": True}),
                manage=self.manage,
                provision=self.provision,
                android=Mock(),
                note=Mock(),
            ),
            patch.object(acceptance.media_check, "available", return_value=True),
            patch.object(interchange, "exercise", side_effect=exercise),
            patch.object(interchange.showcase, "render", return_value="index.html") as render,
            patch.object(sys, "argv", ["cutleaf", flag]),
            patch("builtins.print") as output,
        ):
            status = self.main()
        report = parse_json(output.call_args.args[0])
        self.assertEqual(status, 0 if report["phase"] == "verified" else 3)
        self.assertEqual(render.called, flag == "--cross-check" and report["phase"] == "verified")
        return report

    def test_remove_only_fresh_pair_after_success(self):
        report = self.check()
        self.assertEqual(report["phase"], "verified")
        self.assertTrue(report["cleanup"]["removed"])
        self.manage.assert_called_once_with(self.name, "rm", identity=self.identity)
        self.device.down.assert_called_once_with(remove=True)

    def test_ios_boot_failure_after_registration_still_removes_both(self):
        def broken(*args, **kwargs):
            self.register(*args, **kwargs)
            raise Failure("BOOT_FAILED", "Provisioning interrupted.", 3)

        self.provision.side_effect = broken
        report = self.check()
        self.assertEqual(report["error"]["code"], "BOOT_FAILED")
        self.assertTrue(report["cleanup"]["removed"])
        self.manage.assert_called_once_with(self.name, "rm", identity=self.identity)
        self.device.boot.assert_not_called()
        self.device.down.assert_called_once_with(remove=True)

    def test_android_creation_error_after_registration_only_removes_that_avd(self):
        def broken(*args):
            self.create(*args)
            raise OSError("Interrupted")

        self.device.create.side_effect = broken
        report = self.check()
        self.assertTrue(report["cleanup"]["removed"])
        self.provision.assert_not_called()
        self.manage.assert_not_called()
        self.device.down.assert_called_once_with(remove=True)

    def test_existing_same_project_avd_cannot_be_adopted_as_temporary(self):
        self.create(acceptance.SAMPLE / "android", acceptance.BUNDLE)
        report = self.check()
        self.assertFalse(report["cleanup"]["removed"])
        self.device.create.assert_not_called()
        self.device.down.assert_not_called()
        self.provision.assert_not_called()

    def test_regular_check_still_reuses_the_registered_pair(self):
        self.create(acceptance.SAMPLE / "android", acceptance.BUNDLE)
        self.device.create.side_effect = None
        self.provision.side_effect = None
        self.sandbox(self.name)
        self.assertEqual(self.check("--check")["phase"], "verified")
        self.provision.assert_called_once_with(self.name, self.config, None, reuse=True)
        self.device.boot.assert_called_once_with()
        self.manage.assert_not_called()
        self.device.down.assert_not_called()

    def test_ios_replacement_only_removes_android(self):
        report = self.check(replacement="ios")
        self.assertEqual((report["phase"], report["stage"]), ("blocked", "cleanup"))
        self.manage.assert_not_called()
        self.device.down.assert_called_once_with(remove=True)

    def test_android_replacement_only_removes_ios(self):
        report = self.check(replacement="android")
        self.assertEqual((report["phase"], report["stage"]), ("blocked", "cleanup"))
        self.manage.assert_called_once_with(self.name, "rm", identity=self.identity)
        self.device.down.assert_not_called()
