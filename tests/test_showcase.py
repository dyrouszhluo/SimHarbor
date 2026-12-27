import json
import re
from pathlib import Path
from unittest.mock import patch

from examples.Cutleaf.tools import interchange, showcase
from simharbor.common import mkdir
from tests.base import Case


class ShowcaseTests(Case):
    def setUp(self):
        super().setUp()
        self.folder = mkdir(self.root / "新建 案例")
        self.pair = self.folder / "runs/paired #01"
        self.report = {
            "phase": "verified",
            "cleanup": {"removed": True},
            "iosBuild": {"kind": "bazel"},
            "paired": {
                "phase": "verified",
                "evidence": str(self.pair),
                "platforms": {
                    "ios": {"assertions": 15, "checks": {"foo": True}},
                    "android": {"assertions": 7, "tests": 12, "checks": {"bar": True}},
                },
            },
        }
        for file in (
            self.pair / "ios/Cutleaf.mp4",
            self.pair / "android/Cutleaf.mp4",
            self.folder / "append/coast.mp4",
            self.folder / "append/portrait.mp4",
            self.folder / "ios-to-android/roundtrip.mp4",
            self.folder / "android-to-ios/roundtrip.mp4",
            self.folder / "android-to-ios/reimported.mp4",
        ):
            mkdir(file.parent)
            file.write_bytes(b"test")

    def test_report_uses_relative_urls_and_does_not_embed_raw_evidence(self):
        self.report["log"] = "private trace </script><script>alert(42)</script>"
        page = showcase.render(self.folder, self.report).read_text()
        self.assertNotIn(str(self.root), page)
        self.assertNotIn("private trace", page)
        self.assertNotIn("alert(42)", page)
        config = json.loads(re.search(r'<script id="data"[^>]*>([^<]+)</script>', page).group(1))
        self.assertEqual(config["tests"], 12)
        self.assertEqual(config["assertions"], 22)
        self.assertEqual(config["checks"], 2)
        self.assertEqual(config["averageFps"], {"ios": None, "android": None})
        self.assertNotIn("Android 60 fps", page)
        self.assertEqual(config["profile"], "Bazel")
        self.assertEqual(config["media"]["ios"], "runs/paired%20%2301/ios/Cutleaf.mp4")
        self.assertEqual(len(config["media"]), 7)
        self.assertNotIn("walkthrough", config["media"])
        self.assertEqual(config["evidence"], "cross-check.json")
        original = self.folder / "index.html"
        with self.assertRaises(FileExistsError):
            showcase.render(self.folder, self.report)
        self.assertEqual(page, original.read_text())

    def test_show_actual_average_frame_rates_including_a_partial_tail(self):
        sources = self.report["paired"]["platforms"]
        sources["ios"]["media"] = {"frameRate": "30/1"}
        sources["android"]["media"] = {"frameRate": "452/15"}
        page = showcase.render(self.folder, self.report).read_text()
        config = json.loads(re.search(r'<script id="data"[^>]*>([^<]+)</script>', page).group(1))
        self.assertEqual(config["averageFps"], {"ios": 30.0, "android": 452 / 15})
        for rate in ("0/0", "30/0", "N/A", None, "1e99/1"):
            self.assertIsNone(showcase._mean_fps({"media": {"frameRate": rate}}))

    def test_never_show_verified_for_a_failed_run_or_unfinished_cleanup(self):
        for change in [{"phase": "failed"}, {"cleanup": {"removed": False}}]:
            self.raises("INVALID_ARGUMENT", showcase.render, self.folder, {**self.report, **change})
        self.assertFalse((self.folder / "index.html").exists())

    def test_outside_movie_is_rejected_even_via_symlink(self):
        original = self.pair / "ios/Cutleaf.mp4"
        outside = self.root / "external.mp4"
        original.rename(outside)
        original.symlink_to(outside)
        self.raises("INVALID_ARGUMENT", showcase.render, self.folder, self.report)
        self.assertFalse((self.folder / "index.html").exists())

    def test_preview_io_failure_does_not_overwrite_the_host_verdict(self):
        def finish(ios, avd, directory, report, note):
            report.update(phase="verified", stage="complete")

        with (
            patch.object(interchange, "exercise", side_effect=finish),
            patch.object(showcase, "render", side_effect=OSError("viewer not written")),
        ):
            result = interchange.run(lambda: ("ios", "avd"), lambda: None, lambda _: None)
        self.assertEqual(result["previewError"], "viewer not written")
        self.assertEqual(result["phase"], "verified")
        self.assertNotIn("preview", result)
        self.assertEqual(json.loads((Path(result["evidence"]) / "cross-check.json").read_text()), result)
