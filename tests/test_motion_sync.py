"""Shared-refresh validation must expose offsets, lags, missing samples and stale IDs."""

import contextlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from simharbor import cli, motion_compare, motion_fit, motion_native, motion_sync, system_motion
from simharbor.common import write_json
from simharbor.errors import Failure
from tests.base import Case
from tests.test_motion_fit import trace


def replica(key="a", **kw):
    return {**trace(key, **kw), "node": "lab-replay"}


class SharedClock(Case):
    def setUp(self):
        super().setUp()
        self.limits = motion_fit.limits_for("y", max_gap_ms=25)

    def compare(self, other, **kwargs):
        return motion_sync.compare(trace(), other, "y", self.limits, **kwargs)

    def test_same_recording_distinct_nodes_only(self):
        for other in (trace(), replica("b"), replica(platform="android")):
            with self.assertRaises(Failure):
                self.compare(other)
        result = self.compare(replica(), same_frame=True)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(len(result["events"]), 5)
        self.assertEqual(result["peak"], 0)
        self.assertEqual(result["samples"], 25)
        self.assertEqual(result["points"][0], [32, 500, 500])
        self.assertTrue(all(m["timeDifferenceMs"] == 0 for m in result["events"]))

    def test_real_shared_ticks_reproduce_recorded_errors_and_native_clock(self):
        root = Path(__file__).resolve().parents[1] / "examples/MotionLab/traces"
        for platform in ("ios", "android", "harmony"):
            with self.subTest(platform=platform):
                sample = root / platform
                proof = json.loads((sample / "sync.json").read_bytes())
                system, replay = (
                    motion_compare._read(sample / f"sync-{side}.json", platform) for side in ("system", "replay")
                )
                result = motion_sync.compare(system, replay, "y", {**self.limits, "peak": 1}, same_frame=True)
                self.assertEqual(proof["recordingId"], result["recordingId"])
                self.assertEqual(
                    proof["test"],
                    {k: v for k, v in result.items() if k not in ("format", "recordingId", "points")},
                )
                if platform == "harmony":
                    self.assertEqual(result["outcome"], "failed")
                    self.assertGreater(result["observedPeak"], 46)
                    self.assertTrue(result["gaps"])
                else:
                    self.assertEqual(result["outcome"], "passed")
                    self.assertEqual(len(result["events"]), 5)

    def test_viewer_is_self_contained_and_escapes_recorded_names(self):
        raw = replica()
        raw["node"] = "</script><script>alert(0)</script>"
        page = motion_sync.viewer(self.compare(raw))
        self.assertNotIn(raw["node"].encode(), page)
        self.assertNotIn(b"__SYNC_JSON__", page)
        self.assertIn(b"default-src 'none'", page)

    def test_no_realignment_of_early_or_late_frames_and_no_offset_subtraction(self):
        shifted = self.compare(replica(offset=503))
        self.assertEqual((shifted["outcome"], shifted["peak"]), ("failed", 3))
        right = replica()
        for prev, row in zip(trace()["samples"], right["samples"][1:]):
            row["value"] = prev["value"]
        result = self.compare(right, same_frame=True)
        self.assertEqual(result["outcome"], "failed")
        self.assertTrue(all(m["frameDifference"] == 1 for m in result["events"]))
        self.assertGreater(result["peak"], 9)
        right = replica()
        right["samples"][3]["value"]["y"] = 500
        self.assertEqual(self.compare(right)["outcome"], "passed")
        self.assertEqual(self.compare(right, same_frame=True)["reasons"], ["frame-mismatch"])
        self.assertEqual(self.compare(replica(), expected=160)["reasons"], ["distance"])

    def test_measured_error_survives_a_gap_and_cannot_be_retried_away(self):
        self.assertEqual(self.compare(replica(distance=0))["outcome"], "failed")
        left, right = trace(), replica()
        for raw in (left, right):
            for sample in raw["samples"][10:]:
                sample["t"] += 48
        result = motion_sync.compare(left, right, "y", self.limits)
        self.assertEqual((result["outcome"], result["observedPeak"]), ("inconclusive", 0))
        right["samples"][10]["value"]["y"] += 38
        result = motion_sync.compare(left, right, "y", self.limits)
        self.assertEqual((result["outcome"], result["observedPeak"]), ("failed", 38))
        self.assertEqual(result["observedPeakMs"], 208)
        self.assertIn("peak", result["reasons"])

    def test_incomplete_shared_timebase_cannot_pass(self):
        for kind in ("unmatched", "missed", "partial", "gap"):
            other = replica()
            if kind == "partial":
                other["partial"] = True
            elif kind == "unmatched":
                other["samples"][10]["t"] += 0.01
            elif kind == "missed":
                other["samples"][10]["missed"] = 1
            else:
                del other["samples"][10]
            self.assertEqual(self.compare(other)["outcome"], "inconclusive", kind)

    def test_cli_preserves_original_refreshes_and_outcome(self):
        a, b, out = [self.root / (key + ".json") for key in ("left", "right", "rows")]
        write_json(a, trace())
        write_json(b, replica(offset=502))
        cmd = ["motion-sync", str(a), str(b), "--peak", "1", "--out", str(out)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(cmd), 1)
            self.assertNotEqual(cli.main(cmd), 0)
        saved = json.loads(out.read_bytes())
        self.assertEqual(saved["peak"], 2)
        self.assertEqual(saved["points"][1][0], 48)

    def test_cli_checks_both_destinations_before_writing(self):
        left, right, busy, fresh = (self.root / key for key in ("left", "right", "busy", "fresh"))
        write_json(left, trace())
        write_json(right, replica())
        busy.write_text("keep")
        link = self.root / "link"
        link.symlink_to(fresh)
        for out, page in ((busy, fresh), (fresh, busy), (link, fresh), (fresh, fresh), (fresh / "a", fresh)):
            args = ["motion-sync", left, right, "--out", out, "--html", page]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertNotEqual(cli.main(list(map(str, args))), 0)
            self.assertFalse(fresh.exists())
            self.assertEqual(busy.read_text(), "keep")
            self.assertTrue(link.is_symlink())

    def test_probes_are_separate_from_videos_and_keep_the_failed_round(self):
        ref = self.root / "system.json"
        out = self.root / "proof"
        write_json(ref, trace())
        args = [
            "ios",
            "--paired-from",
            str(ref),
            "--paired-probes",
            "--same-frame",
            "--attempts",
            "2",
            "--out",
            str(out),
        ]
        dev = Mock(platform="ios", node="lab-sheet")
        dev.capture.side_effect = [SimpleNamespace(key=x) for x in ("b", "c", "d", "e")]

        def sample(rec, platform, node):
            if node == "lab-sheet":
                return trace(rec.key)
            return {**replica(rec.key, offset=503 if rec.key == "d" else 500), "partial": rec.key == "b"}

        with (
            patch.object(motion_native, "session", return_value=contextlib.nullcontext(dev)),
            patch.object(motion_compare, "trace", side_effect=sample),
            patch("simharbor.media_check.available", return_value=False),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(system_motion.main(args), 1)
        report = json.loads((out / "run.json").read_bytes())
        self.assertEqual(report["probeOutcome"], "failed")
        self.assertNotIn("paired", report)
        self.assertEqual(
            [a["outcome"] for a in report["probeAttempts"]], ["inconclusive", "passed", "failed", "passed"]
        )
        self.assertEqual(dev.capture.call_count, 4)
        self.assertFalse(list(out.glob("*.mp4")))
        self.assertTrue((out / "probes-2-1-system.json").exists())
        self.assertTrue((out / "probes-2-1-replay.json").exists())
        self.assertEqual(json.loads((out / "probes-2-1.json").read_bytes())["peak"], 3)

    def test_missing_or_broken_rgb_cannot_erase_a_measured_violation(self):
        for i, (shift, outcome) in enumerate(((0, "inconclusive"), (4, "failed"))):
            trial = {
                "outcome": "incomplete",
                "source": "paired-from",
                "reasons": [],
                "runs": [],
                "repeats": 1,
                "attemptsPerCapture": 1,
                "features": {"durationMs": 384},
                "limits": self.limits,
            }
            out = self.root / f"missing-{i}"
            out.mkdir()
            dev = Mock(platform="ios", node="lab-sheet")

            def retrieve(key, rgb, broken=bool(shift)):
                if broken:
                    rgb.write_bytes(b"{")

            dev.capture.return_value = SimpleNamespace(recording_id="a" * 32)
            dev.get_layers.side_effect = retrieve
            pair = [trace(), replica(offset=500 + shift)]
            with (
                patch.object(motion_compare, "trace", side_effect=pair),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                system_motion.paired_probes(dev, out, trial, False, rgb=True)
            check = trial["probeAttempts"][0]
            self.assertEqual(check["peak"], shift)
            self.assertEqual(trial["outcome"], outcome)
            self.assertIn("rgb-unavailable", check["reasons"])
            self.assertEqual(check["rgbFailure"], "INVALID_JSON" if shift else "INVALID_ARGUMENT")
            self.assertTrue((out / "probes-1-1.html").exists())
            self.assertFalse((out / "probes-1-1-rgb.json").exists())

    def test_phase_is_not_reset_after_a_bad_video_or_a_reused_capture(self):
        trial = {
            "outcome": "failed",
            "traceOutcome": "passed",
            "reasons": ["paired"],
            "runs": [],
            "repeats": 1,
            "attemptsPerCapture": 2,
            "features": {"durationMs": 384},
            "limits": self.limits,
            "pairedAttempts": [{"recordingId": "a" * 32}],
        }
        device = Mock(platform="ios", node="lab-sheet")
        with (
            patch.object(motion_compare, "trace", return_value=trace()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            system_motion.paired_probes(device, self.root, trial, False)
        self.assertEqual(device.capture.call_count, 1)
        self.assertEqual(trial["probeFailure"]["code"], "REUSED_CAPTURE")
        self.assertEqual(trial["probeOutcome"], "inconclusive")
        self.assertEqual(trial["outcome"], "failed")
