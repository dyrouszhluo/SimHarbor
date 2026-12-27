"""Synchronous display checks always retain the original timeline and missed attempts."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from simharbor import motion_paired, motion_pixels, system_motion
from simharbor.errors import Failure
from simharbor.harmony_window import _owner
from tests.test_motion_pixels import STEPS, frame


def observation(steps=STEPS):
    return [None if d is None else (464 - d, 176) for d in steps]


def compare(left, right, times=None, **kwargs):
    times = times or [n * 16 for n in range(len(left))]
    info = {"width": 384, "height": 768, "ptsMs": times, "durationMs": times[-1] + 16}
    return motion_paired.compare(info, "ios", left, right, **kwargs)


class SynchronousTests(unittest.TestCase):
    def test_identical_curves_one_frame_late_must_fail(self):
        baseline = observation()
        perfect = compare(baseline, baseline)
        self.assertEqual(perfect["outcome"], "passed")
        self.assertEqual(perfect["peakPx"], 0)
        self.assertEqual(perfect["firstPtsMs"], 80)
        self.assertEqual(perfect["points"][0], [80, 462, 462])
        late = compare(baseline, observation([0] + STEPS[:-1]))
        self.assertEqual(late["outcome"], "failed")
        self.assertIn("peakPx", late["reasons"])
        self.assertEqual(late["peakPx"], 16)
        self.assertEqual(late["endErrorPx"], 0)
        self.assertEqual(late["points"][0], [80, 462, 464])
        self.assertEqual(late["points"][-1][0], perfect["endPtsMs"] + 16)
        self.assertEqual(late["peakPtsMs"], 16 * 10)
        self.assertEqual([c["frameDifference"] for c in late["crossings"]], [1, 1, 1])
        self.assertEqual([c["timeDifferenceMs"] for c in late["crossings"]], [16] * 3)
        self.assertEqual(len(perfect["crossings"]), 3)
        self.assertEqual(perfect["overLimitFrames"], 0)

    def test_strict_gate_can_only_tighten_and_counts_bad_frames(self):
        baseline = observation()
        other = baseline.copy()
        other[11] = (other[11][0] + 2, 176)
        strict = compare(baseline, other, max_px=1)
        self.assertEqual(strict["overLimitFrames"], 1)
        self.assertEqual(strict["reasons"], ["peakPx"])
        self.assertEqual(compare(baseline, other, max_px=2)["outcome"], "passed")
        self.assertEqual(compare(baseline, baseline, max_px=0)["outcome"], "passed")
        self.assertEqual(compare(baseline, other, max_px=900)["limits"]["peakPx"], 4)
        with self.assertRaises(Failure):
            compare(baseline, other, max_px=float("nan"))

    def test_timing_diagnostics_use_recorded_pts_and_signed_frame_count(self):
        early = observation(STEPS[1:] + [160])
        times = [i * 14 + (8 if i >= 12 else 0) for i in range(len(early))]
        check = compare(observation(), early, times)
        middle = check["crossings"][1]
        self.assertEqual(middle["percent"], 50)
        self.assertEqual(middle["frameDifference"], -1)
        self.assertEqual(middle["timeDifferenceMs"], -22)
        self.assertEqual(check["outcome"], "failed")

    def test_obstruction_and_long_gap_cannot_pass(self):
        baseline = observation()
        hidden = baseline.copy()
        hidden[12] = None
        self.assertEqual(compare(baseline, hidden)["outcome"], "inconclusive")
        self.assertEqual(compare(hidden, hidden)["outcome"], "inconclusive")
        times = [n * 16 + (400 if n >= 11 else 0) for n in range(len(STEPS))]
        self.assertEqual(compare(baseline, baseline, times)["outcome"], "inconclusive")
        frozen = observation([0] * len(STEPS))
        self.assertEqual(compare(baseline, frozen)["outcome"], "failed")

    def test_card_in_left_half_is_not_used_twice(self):
        def half(y):
            rgb = frame(y)[192 * 384 * 3 : 576 * 384 * 3]
            return b"".join(rgb[i : i + 3] for i in range(0, len(rgb), 6))

        def halves(left, right):
            return b"".join(
                buf[(y * 192 + 48) * 3 : (y * 192 + 144) * 3] for y in range(384) for buf in (left, right)
            )

        left, right = half(464), half(400)
        rgb = halves(left, right)
        self.assertEqual(motion_pixels._detect(rgb, 48, 48), (272, 88))
        self.assertEqual(motion_pixels._detect(rgb, 144, 48), (208, 88))
        self.assertIsNone(motion_pixels._detect(halves(left, bytes(len(left))), 144, 48))
        self.assertIsNone(motion_pixels._detect(halves(right, left)))

    def test_only_missing_capture_retries_and_all_attempts_survive(self):
        captures = []

        def capture(scene, settle, screen):
            screen.write_bytes(scene.encode())
            captures.append(screen)
            return SimpleNamespace(recording_id=str(len(captures)) * 32)

        device = SimpleNamespace(platform="ios", screen_method="simctl", capture=capture)
        result = {
            "outcome": "passed",
            "features": {"durationMs": 300},
            "attemptsPerCapture": 4,
            "repeats": 2,
            "reasons": [],
        }
        seen = [{"outcome": "inconclusive", "reasons": ["gap"]}, {"outcome": "failed", "reasons": ["peakPx"]}]
        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(motion_paired, "inspect", side_effect=seen + [{"outcome": "passed", "reasons": []}]),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            out = Path(td)
            system_motion.screen_pair(device, out, result, paired=True)
            self.assertEqual(result["outcome"], "failed")
            self.assertEqual(result["traceOutcome"], "passed")
            self.assertEqual(result["reasons"], ["paired"])
            self.assertEqual(len(captures), 3)
            self.assertTrue(captures[0].is_file())
            self.assertEqual((out / "screen-paired.mp4").read_bytes(), b"paired-scroll")
            self.assertEqual(json.loads((out / "screen-paired-1-2.json").read_text()), result["paired"])

    def test_only_an_acknowledged_discard_can_retry_without_a_movie(self):
        rejected = Failure("COMPONENT_REJECTED", "Discarded", 3, reason="order", recordingId="3" * 32)
        device = Mock(platform="harmony", screen_method="ArkUI ComponentSnapshot", component_timing=None)
        result = {
            "outcome": "incomplete",
            "source": "paired-from",
            "features": {"durationMs": 752},
            "attemptsPerCapture": 1,
            "repeats": 1,
            "reasons": [],
        }
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()):
            out = Path(tmp)
            device.capture.side_effect = rejected
            system_motion.screen_pair(device, out, result, paired=True)
            self.assertEqual(result["outcome"], "inconclusive")
            self.assertEqual(result["paired"]["reasons"], ["component-order"])
            self.assertFalse((out / "screen-paired.mp4").exists())
            self.assertNotIn("traceOutcome", result)
            device.capture.side_effect = Failure("WATCH_NO_RECEIPT", "Uncertain", 3)
            device.capture.reset_mock()
            result.update(attemptsPerCapture=3, reasons=[], outcome="incomplete")
            system_motion.screen_pair(device, out, result, paired=True)
            self.assertEqual(result["pairedFailure"]["code"], "WATCH_NO_RECEIPT")
            self.assertEqual(device.capture.call_count, 1)

    def test_window_is_pinned_to_disposable_motion_lab_only(self):
        device = Mock(managed=False, bundle="dev.simharbor.motionlab", target="emulator")
        instance = Mock()
        instance._launcher_pid.return_value = 777
        instance.status.return_value = {"target": "emulator"}
        with self.assertRaises(Failure):
            _owner(device, instance)
        device._foreground.assert_not_called()
        device.managed = True
        self.assertEqual(_owner(device, instance), 777)
        device._foreground.assert_called_once()
        device.bundle = "another.bundle"
        with self.assertRaises(Failure):
            _owner(device, instance)
        device.bundle = "dev.simharbor.motionlab"
        instance.status.return_value = {"target": "different"}
        with self.assertRaises(Failure):
            _owner(device, instance)
        instance._launcher_pid.return_value = None
        with self.assertRaises(Failure):
            _owner(device, instance)
