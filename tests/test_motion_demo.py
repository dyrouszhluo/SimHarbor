"""The walkthrough must recompute both successes and regressions without a device."""

import contextlib
import io
import json
from unittest.mock import patch

from simharbor import motion_demo, motion_native
from tests.base import Case


class MotionDemoTests(Case):
    def test_rebuild_export_and_reject_output_reuse(self):
        out = self.root / "Offline motion"
        with (
            patch.object(motion_native, "session", side_effect=AssertionError("unexpected live measurement")),
            contextlib.redirect_stdout(io.StringIO()) as console,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(motion_demo.main(["--out", str(out)]), 0)
            report = json.loads(console.getvalue())["data"]
            self.assertEqual(report.pop("report"), str(out / "index.html"))
            self.assertEqual(report, json.loads((out / "summary.json").read_bytes()))
            self.assertEqual(report["source"], "example")
            html = (out / "index.html").read_bytes()
            self.assertNotIn(b"__DEMO_JSON__", html)
            self.assertNotIn(str(self.root).encode(), html)
            self.assertEqual(motion_demo.main(["--out", str(out)]), 2)
            self.assertEqual((out / "index.html").read_bytes(), html)
        p = report["platforms"]
        self.assertEqual(set(p), {"ios", "android", "harmony"})
        for name, row in p.items():
            folder = out / name
            self.assertEqual(row["fit"], "passed")
            self.assertEqual(row["sync"], "failed" if name == "harmony" else "passed")
            self.assertTrue((folder / "sync.html").is_file())
            for suffix in ("kt", "swift", "ts"):
                self.assertTrue((folder / row["reference"] / f"SimHarborMotion.{suffix}").is_file())
        self.assertGreater(p["harmony"]["gaps"], 0)
        for platform, peak in (("ios", 4976), ("android", 486)):
            self.assertEqual(p[platform]["mismatch"]["maxChangedPixels"], peak)
            self.assertEqual(p[platform]["match"]["framesDifferent"], 0)
        for platform, count, missing in (("ios", 63, 0), ("android", 174, 5)):
            data = p[platform]["calibrated"]
            self.assertEqual(data["framesDifferent"], 0)
            self.assertEqual((data["framesCompared"], data["inconclusive"]), (count, missing))
            self.assertEqual(data["rounds"], 3)
            folder = out / platform / "calibrated"
            series = json.loads((folder / "run.json").read_bytes())
            self.assertEqual(series["source"], "example")
            self.assertEqual(series["playbackSha256"], data["playbackSha256"])
            self.assertEqual(len(series["probeAttempts"]), 3 + missing)
            self.assertEqual(len(series["runs"]), 6 if platform == "ios" else 8)
            for item in series["probeAttempts"]:
                self.assertTrue((folder / (item["name"] + ".html")).is_file())

    def test_every_measured_attempt_is_required(self):
        device = motion_demo.Example("android", calibrated=True)
        # Simulate a report that drops the first inconclusive recording.
        result = {
            "runs": device.manifest["runs"],
            "probeAttempts": [t for t in device.manifest["probeAttempts"] if t["outcome"] == "passed"],
        }
        with self.assertRaises(motion_demo.Failure) as exc:
            device.verify_series(device.root, result)
        self.assertEqual(exc.exception.code, "SAMPLE_CHANGED")

    def test_changed_control_cannot_be_mistaken_for_a_working_demo(self):
        folder = self.root / "changed"
        with (
            patch.object(motion_demo.system_motion, "experiment", return_value={"outcome": "inconclusive"}),
            contextlib.redirect_stdout(io.StringIO()) as console,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(motion_demo.main(["--out", str(folder)]), 3)
            self.assertEqual(json.loads(console.getvalue())["error"]["code"], "SAMPLE_CHANGED")
        self.assertFalse((folder / "index.html").exists())
