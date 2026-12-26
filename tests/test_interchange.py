"""A cross-edit run must not modify a retained project or accept unrelated movies."""

import os
import runpy
import sys
from pathlib import Path
from unittest.mock import Mock, patch

from examples.Cutleaf.tools import interchange
from simharbor import build, host
from simharbor.common import home, parse_json
from simharbor.errors import Failure
from simharbor.runtime import binary_digest
from tests.base import Case


class CrossCheckTests(Case):
    def test_only_the_callers_bazel_cache_is_shared_between_new_pairs(self):
        parent = home()
        cache = build.bazel_cache()
        roots = []

        def check_cache():
            roots.append(home())
            self.assertNotEqual(home(), parent)
            self.assertEqual(build.bazel_cache(), cache)
            self.assertFalse((home() / "cache").exists())
            raise Failure("NO_AVD", "No emulator.", 3)

        for _ in range(2):
            interchange.run(check_cache, Mock(), Mock())
        self.assertNotEqual(*roots)
        with patch.dict(os.environ, SIMHARBOR_HOME=str(self.root / "unrelated")):
            self.assertNotEqual(build.bazel_cache(), cache)

    def test_new_home_scopes_setup_check_and_cleanup_even_if_platform_is_blocked(self):
        previous = home()
        roots = []

        def start():
            roots.append(home())
            raise Failure("NO_AVD", "No emulator.", 3)

        result = interchange.run(start, lambda: roots.append(home()), Mock())
        self.assertEqual(home(), previous)
        self.assertEqual(roots, [Path(result["evidence"])] * 2)
        self.assertEqual(roots[0].parent, previous / "runs")
        self.assertEqual((result["phase"], result["stage"]), ("blocked", "setup"))
        self.assertEqual(result["error"]["code"], "NO_AVD")
        self.assertTrue(result["cleanup"]["removed"])
        self.assertEqual(parse_json((roots[0] / "cross-check.json").read_bytes()), result)
        self.assertTrue(self.work.exists())

    def test_unfinished_cleanup_cannot_report_success_or_remove_primary_failure(self):
        cleanup = Mock(side_effect=Failure("STOP_INCOMPLETE", "Drive still active.", 3))

        def complete(ios, avd, directory, report, note):
            report.update(phase="verified", stage="complete")

        with patch.object(interchange, "exercise", side_effect=complete):
            result = interchange.run(lambda: ("ios", "avd"), cleanup, Mock())
        self.assertEqual((result["phase"], result["stage"]), ("blocked", "cleanup"))
        self.assertFalse(result["cleanup"]["removed"])
        with patch.object(interchange, "exercise", side_effect=Failure("MEDIA_MISMATCH", "Duration.", 1)):
            result = interchange.run(lambda: ("ios", "avd"), cleanup, Mock())
        self.assertEqual(result["phase"], "failed")
        self.assertEqual(result["error"]["code"], "MEDIA_MISMATCH")
        self.assertFalse(result["cleanup"]["removed"])

    def test_interrupt_also_runs_cleanup_and_restores_the_callers_home(self):
        previous = os.environ["SIMHARBOR_HOME"]
        cleanup = Mock()
        with self.assertRaises(KeyboardInterrupt):
            interchange.run(Mock(side_effect=KeyboardInterrupt), cleanup, Mock())
        self.assertEqual(os.environ["SIMHARBOR_HOME"], previous)
        cleanup.assert_called_once_with()

    def test_refuse_single_platform_and_mixed_modes_before_device_creation(self):
        with patch.object(sys, "path", sys.path.copy()):
            main = runpy.run_path(str(host.ROOT / "scripts/cutleaf"))["main"]
        for arg in ("--ios-only", "--check", "--stop"):
            with (
                patch.object(sys, "argv", ["cutleaf", "--cross-check", arg]),
                patch.object(sys, "stderr"),
                patch.object(interchange, "run") as start,
                self.assertRaises(SystemExit) as error,
            ):
                main()
            self.assertEqual(error.exception.code, 2)
            start.assert_not_called()

    def test_no_reedit_until_both_standalone_exports_pass(self):
        with (
            patch.object(interchange, "Acceptance") as suite,
            patch.object(interchange, "Device") as device,
        ):
            suite.return_value.run.return_value = {"phase": "failed"}
            app = Mock()
            app.state.return_value = {"lastBuild": {"kind": "bazel", "cache": {"diskHits": 15}}}
            result = interchange.run(lambda: (app, "avd"), Mock(), Mock())
            self.assertEqual((result["phase"], result["stage"]), ("failed", "paired"))
            self.assertEqual(result["iosBuild"]["cache"]["diskHits"], 15)
            device.assert_not_called()

    def test_different_preview_stops_before_half_speed_reedit(self):
        directory = self.root / "source"
        (directory / "ios").mkdir(parents=True)
        movie = directory / "ios/Cutleaf.mp4"
        movie.write_bytes(b"iOS")
        expected = {"ios": {"sha256": binary_digest(movie)}, "android": {"sha256": "a" * 64}}

        def changed(device, folder, from_preview):
            (folder / "square.mp4").write_bytes(b"changed")
            return {"passed": True, "cancelPreserved": True}

        with (
            patch.object(interchange, "Acceptance") as suite,
            patch.object(interchange, "Device") as device,
            patch.object(interchange.android_edits, "exercise", side_effect=changed) as append,
            patch.object(interchange.ios_edits, "exercise") as import_ios,
        ):
            suite.return_value.directory = directory
            suite.return_value.run.return_value = {"phase": "verified", "platforms": expected}
            device.return_value.status.return_value = {
                "state": "booted",
                "avd": "avd",
                "package": interchange.BUNDLE,
                "project": str(interchange.SAMPLE / "android"),
            }
            app = Mock()
            app.state.return_value = {"lastBuild": {"kind": "bazel", "cache": {"diskHits": 15}}}
            result = interchange.run(lambda: (app, "avd"), Mock(), Mock())
        self.assertEqual(result["phase"], "failed")
        self.assertEqual(result["stage"], "append")
        self.assertEqual(result["error"]["code"], "DOCUMENT_CHANGED")
        self.assertEqual(append.call_count, 1)
        import_ios.assert_not_called()
