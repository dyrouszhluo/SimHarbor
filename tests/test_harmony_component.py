"""A HarmonyOS component is one shared render, not a physical display recording."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from simharbor import harmony_component as burst
from simharbor import media_check, motion_paired, motion_video
from simharbor.errors import Failure

KEY = "a" * 32


def sample():
    return {
        "id": KEY,
        "error": "",
        "width": 397,
        "height": 336,
        "format": "rgba",
        "times": [0, 16.125, 34.25, 48.333, 99.9],
        "latency": [20, 12, 15, 20, 24],
        "skipped": 2,
    }


class ComponentChecks(unittest.TestCase):
    def test_cannot_request_from_ordinary_apps_or_unmanaged_target(self):
        for managed, bundle, key in (
            (False, "dev.simharbor.motionlab", KEY),
            (True, "other.app", KEY),
            (True, "dev.simharbor.motionlab", "../file"),
        ):
            with self.subTest(bundle=bundle), self.assertRaises(Failure):
                app = Mock(managed=managed, bundle=bundle)
                burst.request(app, key)
            app._command.assert_not_called()

    def test_reject_corruption_reordering_and_unbounded_work(self):
        self.assertEqual(burst.validate(sample(), KEY), 397 * 336 * 4 * 5)
        for bad in (
            {"id": "b" * 32},
            {"error": "capacity"},
            {"format": "jpeg"},
            {"width": True},
            {"times": [1, 2, 3, 4, 5]},
            {"times": [0, 16, 16, 48, 99]},
            {"latency": [35, 20, 10, 5, 8]},  # three requests outstanding
            {"latency": [24, 1, 10, 11, 12]},  # second returned before first
            {"latency": [1, 1, 2]},
            {"latency": [1, 1, 2, 3, float("nan")]},
            {"skipped": -1},
            {"height": 1111},
            {"width": 1024, "height": 1024, "times": list(range(20)), "latency": [1] * 20},
        ):
            with self.subTest(bad=bad), self.assertRaises(Failure):
                burst.validate({**sample(), **bad}, KEY)

    def test_delayed_images_cannot_pass_or_erase_a_measured_failure(self):
        timing = {"requestMs": [0, 10, 22, 36, 49, 65], "latencyMs": [7, 8, 12, 10, 6, 4]}
        check = {
            "points": [[10, 50, 51], [22, 40, 41], [36, 30, 31], [49, 20, 21]],
            "limits": {"maxGapMs": 50},
            "outcome": "passed",
            "reasons": [],
        }
        normal = copy.deepcopy(check)
        burst.assess(normal, timing.copy())
        self.assertEqual(normal["outcome"], "passed")
        self.assertEqual(normal["component"]["motionMaxLatencyMs"], 12)
        for status, expected in [("passed", "inconclusive"), ("failed", "failed")]:
            for delay in (49, 60):
                item = copy.deepcopy(check)
                item["outcome"] = status
                item["centerOutcome"] = status
                burst.assess(item, {**timing, "latencyMs": [7, 8, 12, 8, delay, 49]})
                self.assertEqual(item["outcome"], expected)
                self.assertEqual(item["centerOutcome"], expected)
                self.assertTrue(item["reasons"])

    @unittest.skipUnless(media_check.available(), "FFmpeg unavailable")
    def test_keep_one_frame_per_request_with_actual_uneven_timestamps(self):
        meta = sample()
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "input"
            out = Path(td) / "output.mp4"
            raw.write_bytes(b"".join(bytes([n * 35, 128, 0, 255]) * 397 * 336 for n in range(5)))
            self.assertEqual(raw.stat().st_size, burst.validate(meta, KEY))
            timing = burst.encode_movie(meta, raw, out)
            info = motion_video.index_movie(out)
            self.assertEqual(info["ptsMs"], meta["times"])
            self.assertEqual(timing["latencyMs"], meta["latency"])
            # No blue cards with white dots in this sequence.
            check = motion_paired.inspect(out, "harmony", burst.METHOD)
            self.assertEqual(check["outcome"], "inconclusive")
            self.assertEqual(check["detectedFrames"], 0)
