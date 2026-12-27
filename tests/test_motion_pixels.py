"""Screen-only motion checks. Generated footage has no app or probe metadata."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from simharbor import media_check, motion_pixels

MOVEMENT = [2, 6, 14, 26, 40, 56, 72, 88, 104, 120, 134, 146, 154, 158, 160]
STEPS = [0] * 5 + MOVEMENT + [160] * 5


def track(steps=STEPS, step=16, times=None, platform="ios", x=0):
    points = [None if s is None else (464 - s + x, 176) for s in steps]
    times = times or [i * step for i in range(len(points))]
    info = {"width": 384, "height": 768, "ptsMs": times, "durationMs": times[-1] + step}
    return motion_pixels._track(info, platform, points)


def frame(*centers, dot=True, rounded=True):
    out = bytearray(bytes((242, 246, 252)) * (384 * 768))
    for center in centers:
        for y in range(-20, 20):
            for x in range(-88, 88):
                dx = max(0, abs(x + 0.5) - 76)
                dy = max(0, abs(y + 0.5) - 8)
                if rounded and dx * dx + dy * dy > 144:
                    continue
                color = (255, 255, 255) if dot and (x + 0.5) ** 2 + (y + 0.5) ** 2 < 36 else (37, 99, 235)
                i = ((center + y) * 384 + 192 + x) * 3
                out[i : i + 3] = bytes(color)
    return out


class PixelMotionTests(unittest.TestCase):
    def test_requires_single_centered_card_with_dot_and_rounding(self):
        def find(*args, **kwargs):
            raw = frame(*args, **kwargs)
            square = raw[192 * 384 * 3 : 576 * 384 * 3]
            rgb = b"".join(square[i : i + 3] for i in range(0, len(square), 6))
            return motion_pixels._detect(rgb)

        self.assertEqual(find(464), (272, 88))
        self.assertIsNone(find())
        self.assertIsNone(find(464, dot=False))
        self.assertIsNone(find(464, rounded=False))
        self.assertIsNone(find(464, 304))

    def test_absolute_media_anchors_and_relative_physical_time(self):
        times = [i * 16 + 120 * (i > 2) for i in range(len(STEPS))]
        a, b = track(), track(times=times)
        self.assertEqual(b["anchorPtsMs"], 184)
        self.assertEqual(b["onsetPtsMs"], 200)
        self.assertEqual(b["points"][0], [0, 462])
        self.assertEqual(b["deltaPx"], -160)
        result = motion_pixels.compare(a, b)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["peakPx"], 0)
        json.dumps([a, b, result], allow_nan=False)

    def test_long_vfr_hold_is_one_image_not_repeated_samples(self):
        times = [0] + [i * 16 + 1500 for i in range(len(MOVEMENT) + 4)]
        b = track([0] + MOVEMENT + [160] * 4, times=times)
        self.assertEqual(b["outcome"], "passed")
        self.assertEqual(b["onsetGapMs"], 1500)
        self.assertEqual(b["motionFrames"], len(MOVEMENT))
        self.assertEqual(b["maxGapMs"], 16)
        self.assertEqual(motion_pixels.compare(track(), b)["peakPx"], 0)

    def test_no_time_scaling_or_seeking_a_better_match(self):
        a = track()
        self.assertEqual(motion_pixels.compare(a, track(step=20))["outcome"], "failed")
        delayed = track([0] * 5 + [2] + MOVEMENT + [160] * 5)
        self.assertEqual(motion_pixels.compare(a, delayed)["peakPx"], 16)
        self.assertEqual(motion_pixels.compare(a, delayed)["outcome"], "passed")
        shifted = track([0] * 5 + [2, 2] + MOVEMENT + [160] * 5)
        self.assertEqual(motion_pixels.compare(a, shifted)["peakPx"], 32)
        self.assertEqual(motion_pixels.compare(a, shifted)["outcome"], "failed")
        self.assertEqual(motion_pixels.compare(a, track(x=6))["outcome"], "failed")
        self.assertEqual(motion_pixels.compare(a, track(x=1))["outcome"], "passed")
        self.assertEqual(motion_pixels.compare(a, track(platform="android"))["outcome"], "inconclusive")

    def test_sparse_missing_or_obscured_is_not_success(self):
        for b in (
            track([None] * 20),
            track(step=90),
            track([0] * 10, step=300),
            track(times=[i * 16 + 500 * (i >= 5) for i in range(len(STEPS))], steps=STEPS[:5] + [30] + STEPS[6:]),
            track([0] * 5 + [60, 90, 160] + [160] * 5),
            track(STEPS[:8] + [None] + STEPS[9:]),
            track(STEPS[5:]),
            track(STEPS[:-5]),
            track(times=[i * 16 + 500 * (i > 9) for i in range(len(STEPS))]),
        ):
            self.assertEqual(motion_pixels.compare(track(), b)["outcome"], "inconclusive")

    def test_missing_tail_reports_only_observed_overlap_without_passing(self):
        short = track(STEPS[:-5])
        self.assertFalse(short["endHoldObserved"])
        result = motion_pixels.compare(track(step=18), short)
        self.assertEqual(result["outcome"], "inconclusive")
        self.assertTrue(result["observedOnly"])
        self.assertEqual(result["comparisonEndMs"], short["durationMs"])
        self.assertGreater(result["peakPx"], 0)

    def test_frozen_or_wrong_direction_is_a_visible_failure(self):
        for b in (track([0] * 32), track([-s for s in STEPS]), track([s / 2 for s in STEPS])):
            self.assertEqual(motion_pixels.compare(track(), b)["outcome"], "failed")

    @unittest.skipUnless(media_check.available(), "FFmpeg unavailable")
    def test_real_h264_round_trip(self):
        ffmpeg = media_check.tool("ffmpeg")
        if b"libx264 " not in subprocess.check_output([ffmpeg, "-hide_banner", "-encoders"], timeout=10):
            self.skipTest("libx264 encoder unavailable")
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
                    "384x768",
                    "-r",
                    "60",
                    "-i",
                    "pipe:0",
                    "-threads",
                    "1",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    path,
                ],
                input=b"".join(frame(464 - s) for s in STEPS),
                check=True,
                timeout=20,
            )
            observed = motion_pixels.inspect(path, "android")
            self.assertEqual(observed["outcome"], "passed", observed)
            self.assertEqual(observed["detectedFrames"], len(STEPS))
            self.assertAlmostEqual(observed["deltaPx"], -160, delta=1)
            self.assertAlmostEqual(observed["onsetPtsMs"], 5 * 1000 / 60, delta=0.1)
