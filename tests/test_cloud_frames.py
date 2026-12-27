import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from simharbor import cloud_frames, media_check
from simharbor.errors import Failure

SOURCE = Path(__file__).resolve().parents[1] / "examples/Cutleaf/Media/Coast.mp4"
PIXEL_BYTES = 3 * media_check.PIXELS


def timeline(count=113, fps=30):
    return [round(i * 1_000_000 / fps) for i in range(count)]


def clip(count=113, fps=30):
    return cloud_frames.Track(timeline(count, fps), [[0, 100, 200]] * count)


class FrameTests(unittest.TestCase):
    def test_equal_luma_does_not_hide_a_single_color_shift_in_the_final_frame(self):
        a, b = clip(), clip()
        # 54 * 61 - 183 * 18 = 0 in the luminance calculation.
        source = bytes([62, 110, 140, 90, 70, 120])
        altered = bytes([123, 92, 140, 151, 52, 120])
        self.assertEqual(media_check.luma(source), media_check.luma(altered))
        a.rgb = (source,) * 113
        b.rgb = a.rgb[:-1] + (altered,)
        result = cloud_frames.compare(a, b)
        self.assertEqual(result["peakLumaMae"], 0)
        self.assertEqual(result["peakRgbIndex"], 112)
        self.assertEqual(result["peakRgbMae"], 61)
        self.assertEqual(result["rows"][-1]["rgbMae"], [61, 18, 0])
        b.rgb = b.rgb[:-1]
        with self.assertRaises(Failure):
            cloud_frames.compare(a, b)
        with self.assertRaises(Failure):
            cloud_frames.rgb_mae(b"rgb", b"")

    def test_reference_checks_the_look_even_if_all_three_apps_skip_the_grade(self):
        raw = bytes([0, 0, 0, 128, 128, 128, 255, 255, 255])
        reference = cloud_frames.amber_reference(raw)
        self.assertEqual(len(reference), 9)
        self.assertTrue(reference[3] > reference[4] > reference[5])
        self.assertGreater(min(cloud_frames.rgb_mae(raw, reference)), 12)

    def test_visits_the_partial_last_frame_and_detects_a_single_bad_frame(self):
        a, b = clip(), clip()
        self.assertEqual(a.summary()["maxGridDeltaMs"], 0)
        self.assertEqual(a.summary()["ptsUs"][-1], 3_733_333)
        b.luma[-1] = [200, 100, 0]
        result = cloud_frames.compare(a, b)
        self.assertEqual(result["compared"], 113)
        self.assertEqual(result["peakIndex"], 112)
        self.assertAlmostEqual(result["peakLumaMae"], 400 / 3, places=5)
        self.assertLess(result["meanLumaMae"], 2)
        self.assertEqual(result["minLumaCorrelation"], -1)

    def test_bidirectional_coverage_and_timestamp_skew(self):
        a, b = clip(), clip(225, 60)
        for left, right in ((a, b), (b, a), (a, clip(112))):
            result = cloud_frames.compare(left, right)
            for side, track in (("left", left), ("right", right)):
                self.assertEqual({r[side] for r in result["rows"]}, set(range(len(track.pts_us))))
            self.assertGreater(result["maxPtsDeltaMs"], 15)
        drifted = clip()
        drifted.pts_us[-1] -= 16_522
        self.assertEqual(drifted.summary()["maxGridDeltaMs"], 16.522)
        self.assertEqual(cloud_frames.compare(a, drifted)["maxPtsDeltaMs"], 16.522)

    def test_duplicate_missing_nonfinite_or_oversized_input_fails_before_video_decode(self):
        for values in (
            [],
            [{}],
            [None],
            [{"pts_time": t} for t in ("0.02", "0.01")],
            [{"pts_time": "0.02"}] * 2,
            [{"pts_time": str(i / 1000)} for i in range(241)],
            *([[{"pts_time": t}] for t in ("nan", "inf", "-2", "4", None, True)]),
        ):
            raw = json.dumps({"frames": values})
            with (
                patch.object(cloud_frames, "run", return_value=raw),
                patch.object(media_check, "decode") as decode,
            ):
                with self.assertRaises(Failure) as exc:
                    cloud_frames.read(SOURCE)
                self.assertEqual(exc.exception.code, "MEDIA_MISMATCH")
                decode.assert_not_called()

    def test_real_pts_required_both_ffprobe_spellings_and_exact_frame_count(self):
        raw = json.dumps({"frames": [{"pkt_pts_time": "0"}, {"pts_time": "0.033333"}]})
        with (
            patch.object(cloud_frames, "run", return_value=raw) as probe,
            patch.object(media_check, "decode") as decode,
        ):
            for n in (0, PIXEL_BYTES, 2 * PIXEL_BYTES - 1, 3 * PIXEL_BYTES):
                decode.return_value = bytes(n)
                with self.assertRaises(Failure) as exc:
                    cloud_frames.read(SOURCE)
                self.assertEqual(exc.exception.code, "MEDIA_MISMATCH")
            decode.return_value = bytes([5]) * (2 * PIXEL_BYTES)
            track = cloud_frames.read(SOURCE)
            self.assertEqual(track.pts_us, [0, 33333])
            self.assertEqual(track.luma[-1][-1], 5)
            self.assertIn("%+#241", probe.call_args.args[0])
            self.assertIn("241", decode.call_args.args)

    @unittest.skipUnless(media_check.available(), "optional FFmpeg tools not installed")
    def test_local_movie_including_partial_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            movie = Path(directory) / "short.mp4"
            # Copy a short section from the bundled sample, without a third-party encoder.
            cloud_frames.run(
                [
                    media_check.tool("ffmpeg"),
                    "-nostdin",
                    "-v",
                    "error",
                    *media_check.local_input(SOURCE),
                    "-an",
                    "-c:v",
                    "copy",
                    "-frames:v",
                    "113",
                    movie,
                ]
            )
            track = cloud_frames.read(movie)
            self.assertEqual(track.summary()["count"], 113)
            self.assertEqual(len(track.luma[0]), media_check.PIXELS)
            result = cloud_frames.compare(track, track)
            self.assertEqual(result["minLumaCorrelation"], 1)
            self.assertEqual(result["peakLumaMae"], 0)
