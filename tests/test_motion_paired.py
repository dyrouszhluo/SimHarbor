"""Synchronous display checks always retain the original timeline and missed attempts."""

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from simharbor import media_check, motion_paired, motion_pixels, system_motion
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
        self.assertEqual(perfect["nextPtsMs"], perfect["endPtsMs"] + 16)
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
        self.assertEqual(perfect["timing"]["outcome"], "passed")
        self.assertEqual(late["timing"]["onset"]["frameDifference"], 1)
        self.assertEqual(late["timing"]["settle"]["timeDifferenceMs"], 16)

    def test_subpixel_motion_can_cross_a_timing_band_one_frame_early(self):
        times = [i * 16 for i in range(len(STEPS))]
        info = {"width": 384, "height": 768, "ptsMs": times, "durationMs": times[-1] + 16}
        system = [*STEPS]
        system[-7] = 158.9
        replay = system.copy()
        replay[-7] = 159.1
        pair = [observation(system), observation(replay)]
        with (
            patch.object(motion_pixels, "_locate", return_value=(info, pair)),
            patch.object(motion_pixels, "compare_pixels", return_value={"outcome": "passed"}),
        ):
            loose = motion_paired.inspect(None, "ios", "fixture", 1)
            self.assertEqual(loose["outcome"], "passed")
            self.assertEqual(loose["timing"]["settle"]["frameDifference"], -1)
            self.assertAlmostEqual(loose["peakPx"], 0.2)
            self.assertEqual([v["frameDifference"] for v in loose["crossings"]], [0, 0, 0])
            strict = motion_paired.inspect(None, "ios", "fixture", 1, same_frame=True)
            self.assertEqual(strict["centerOutcome"], "passed")
            self.assertEqual(strict["outcome"], "failed")
            self.assertEqual(strict["reasons"], ["frame-mismatch"])
            self.assertEqual(strict["timing"]["settle"]["timeDifferenceMs"], -16)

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

    def test_pixel_equality_counts_positions_once_without_realigning_halves(self):
        row = bytes([20, 40, 60, 255, 0, 1, 2, 255])
        frame = bytearray(row * 8)
        self.assertEqual(motion_pixels.different_pixels(frame, 4), 0)
        frame[0:3] = bytes([21, 41, 61])
        self.assertEqual(motion_pixels.different_pixels(frame, 4), 1)
        frame[-2] += 1
        self.assertEqual(motion_pixels.different_pixels(frame, 4), 2)

    def test_pixel_gate_is_independent_and_cannot_hide_a_failure(self):
        left = observation()
        times = [i * 16 for i in range(len(left))]
        info = {"width": 384, "height": 768, "ptsMs": times, "durationMs": times[-1] + 16}
        with (
            patch.object(motion_pixels, "_locate", return_value=(info, [left, left])) as frames,
            patch.object(motion_pixels, "compare_pixels", return_value={"outcome": "failed"}) as inspect,
        ):
            self.assertEqual(motion_paired.inspect(None, "ios", "fixture")["outcome"], "passed")
            strict = motion_paired.inspect(None, "ios", "fixture", exact_pixels=True)
            self.assertEqual(strict["outcome"], "failed")
            self.assertEqual(strict["centerOutcome"], "passed")
            self.assertEqual(strict["reasons"], ["different-pixels"])
            inspect.return_value = {"outcome": "passed"}
            self.assertEqual(
                motion_paired.inspect(None, "ios", "fixture", exact_pixels=True)["outcome"], "passed"
            )
            inspect.side_effect = Failure("INVALID_MEDIA", "bad second decode")
            self.assertEqual(
                motion_paired.inspect(None, "ios", "fixture", exact_pixels=True)["outcome"], "inconclusive"
            )
            frames.return_value = (info, [left, observation([0] + STEPS[:-1])])
            strict = motion_paired.inspect(None, "ios", "fixture", exact_pixels=True)
            self.assertEqual(strict["outcome"], "failed")
            self.assertEqual(strict["reasons"], ["peakPx", "missing-pixels"])

    @unittest.skipUnless(media_check.available(), "FFmpeg unavailable")
    def test_lossless_video_same_position_different_paint(self):
        ffmpeg = media_check.tool("ffmpeg")
        if b"libx264 " not in subprocess.check_output([ffmpeg, "-hide_banner", "-encoders"], timeout=10):
            self.skipTest("libx264 encoder unavailable")
        # Repeat the same half with no spatial registration. Then introduce a
        # small red spot away from the marker on just one side of one frame.
        pixels = bytearray()
        for step in STEPS:
            raw = frame(464 - step)
            for y in range(192, 576):
                pixels.extend(raw[(y * 384 + 96) * 3 : (y * 384 + 288) * 3] * 2)
        with tempfile.TemporaryDirectory() as tmp:
            for change in (False, True):
                with self.subTest(change=change):
                    if change:
                        i = ((9 * 384 + 80) * 384 + 8) * 3
                        pixels[i : i + 12] = bytes([250, 3, 8]) * 4
                    path = Path(tmp) / (str(change) + ".mp4")
                    subprocess.run(
                        [
                            ffmpeg,
                            "-v",
                            "error",
                            "-f",
                            "rawvideo",
                            "-pix_fmt",
                            "rgb24",
                            "-s",
                            "384x384",
                            "-r",
                            "60",
                            "-i",
                            "pipe:0",
                            "-threads",
                            "1",
                            "-c:v",
                            "libx264",
                            "-qp",
                            "0",
                            "-pix_fmt",
                            "yuv444p",
                            path,
                        ],
                        input=pixels,
                        check=True,
                        timeout=20,
                    )
                    result = motion_paired.inspect(path, "ios", "fixture", exact_pixels=True)
                    self.assertEqual(result["centerOutcome"], "passed")
                    self.assertEqual(result["outcome"], "failed" if change else "passed")
                    self.assertEqual(result["pixels"]["framesDifferent"], int(change))
                    self.assertEqual(result["pixels"]["maxChangedPixels"], 4 if change else 0)

    @unittest.skipUnless(media_check.available(), "FFmpeg unavailable")
    def test_high_density_movie_retains_a_single_row_error_in_one_frame(self):
        ffmpeg = media_check.tool("ffmpeg")
        if b"libx264 " not in subprocess.check_output([ffmpeg, "-hide_banner", "-encoders"], timeout=10):
            self.skipTest("libx264 encoder unavailable")

        # One 3x screen. Generate a pair without relying on the detector to
        # calculate either location. Only the right card moves one extra row.
        base = frame(384)
        rows = [bytes(base[(y * 384 + 96) * 3 : (y * 384 + 288) * 3]) for y in range(192, 576) for _ in range(3)]
        pixels = bytearray()
        for i, step in enumerate(STEPS):
            for y in range(1152):
                j = (y - 3 * (80 - step)) % len(rows)
                pixels.extend(rows[j])
                pixels.extend(rows[(j - (i == 11)) % len(rows)])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "screen.mp4"
            subprocess.run(
                [
                    ffmpeg,
                    "-v",
                    "error",
                    "-f",
                    "rawvideo",
                    "-pix_fmt",
                    "rgb24",
                    "-s",
                    "384x1152",
                    "-r",
                    "60",
                    "-i",
                    "pipe:0",
                    "-vf",
                    "scale=1152:1152:flags=neighbor",
                    "-threads",
                    "1",
                    "-c:v",
                    "libx264",
                    "-crf",
                    "10",
                    "-pix_fmt",
                    "yuv420p",
                    path,
                ],
                input=pixels,
                check=True,
                timeout=20,
            )
            result = motion_paired.inspect(path, "ios", "fixture", 0.5)
            self.assertEqual(result["outcome"], "failed", result.get("reasons"))
            self.assertEqual(result["overLimitFrames"], 1)
            self.assertAlmostEqual(result["peakPx"], 1, delta=0.13)
            self.assertAlmostEqual(result["peakPtsMs"], 11000 / 60, delta=0.1)
            self.assertAlmostEqual(result["deltaSystemPx"], -480, delta=0.13)
            rgb = result["pixels"]
            self.assertEqual(rgb["outcome"], "failed")
            self.assertEqual(rgb["framesCompared"], len(result["points"]) + 2)
            self.assertEqual(rgb["pixelsPerHalf"], 1152 * 576)
            self.assertGreater(dict(rgb["samples"])[result["peakPtsMs"]], 0)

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
