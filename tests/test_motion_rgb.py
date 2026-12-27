"""The lossless screen and layer passes must have both spatial and temporal evidence."""

import contextlib
import gzip
import io
import json
from pathlib import Path

from simharbor import cli, motion_compare, motion_fit, motion_rgb, motion_sync, system_motion
from simharbor.common import write_json
from simharbor.errors import Failure
from tests.base import Case

BASE = Path(__file__).resolve().parents[1] / "examples/MotionLab/traces/android/rgb"
LAYERS = BASE.parents[1] / "ios/layers"


class LosslessMotionTests(Case):
    def check_trace(self, prefix):
        a, b = [motion_compare._read(BASE / f"{prefix}-{part}.json") for part in ("system", "replay")]
        limits = motion_fit.limits_for("y", peak=1.0, max_gap_ms=25)
        result = motion_sync.compare(a, b, "y", limits, same_frame=True)
        frames = motion_rgb.load(BASE / f"{prefix}-frames.json", a["recordingId"])
        return result, frames

    def test_real_native_recordings_distinguish_one_pixel_displacement(self):
        for prefix, code, stats in (("match", 0, (67, 0, 0)), ("mismatch", 1, (58, 1, 486))):
            report, frames = self.check_trace(prefix)
            self.assertEqual(report["outcome"], "passed")
            self.assertEqual(report["peak"], code)
            self.assertEqual(len(report["events"]), 5)
            self.assertTrue(all(m["frameDifference"] == 0 for m in report["events"]))
            motion_rgb.attach(report, frames)
            self.assertEqual(report["outcome"], "failed" if code else "passed")
            self.assertTrue(report["rgb"]["pathMatched"])
            self.assertEqual(
                tuple(report["rgb"][k] for k in ("framesCompared", "framesDifferent", "maxChangedPixels")),
                stats,
            )
            paths = [str(BASE / f"{prefix}-{k}.json") for k in ("system", "replay", "frames")]
            out = self.root / f"{prefix}.json"
            page = self.root / f"{prefix}.html"
            cmd = [
                "motion-sync",
                *paths[:2],
                "--rgb-frames",
                paths[2],
                "--peak",
                "1",
                "--out",
                str(out),
                "--html",
                str(page),
            ]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(cmd), code)
            self.assertEqual(json.loads(out.read_bytes()), report)
            self.assertEqual(page.read_bytes(), motion_sync.viewer(report, frames))

    def test_blank_frames_missing_positions_and_gaps_cannot_pass(self):
        result, frames = self.check_trace("match")
        for changes in (
            frames[:2],
            frames[:3] + frames[4:],
            frames[::-1],
            [{**f, "systemY": None} for f in frames],
        ):
            check = {**result, "reasons": []}
            motion_rgb.attach(check, changes)
            self.assertEqual(check["outcome"], "inconclusive")
            self.assertIn("rgb-coverage", check["reasons"])
        result.update(outcome="inconclusive", reasons=["sampling"])
        motion_rgb.attach(result, frames)
        self.assertEqual(result["rgb"]["outcome"], "inconclusive")
        self.assertEqual(result["outcome"], "inconclusive")
        mismatch, different = self.check_trace("mismatch")
        mismatch.update(outcome="inconclusive", reasons=["sampling"])
        motion_rgb.attach(mismatch, different)
        self.assertEqual(mismatch["outcome"], "failed")

    def test_ios_layers_preserve_every_watch_timestamp_including_repeats(self):
        for name, different, peak in (("match", 0, 0), ("mismatch", 16, 4976)):
            a, b = [motion_compare._read(LAYERS / f"{name}-{s}.json") for s in ("system", "replay")]
            limits = motion_fit.limits_for("y", max_gap_ms=25)
            pair = motion_sync.compare(a, b, "y", limits, same_frame=True)
            self.assertEqual(pair["outcome"], "passed")
            file = LAYERS / f"{name}-frames.json"
            frames = motion_rgb.load(file, pair["recordingId"], "ios")
            self.assertEqual(
                motion_rgb.archive(pair["recordingId"], frames, "ios"), json.loads(file.read_bytes())
            )
            self.assertEqual(len(frames[0]["timesMs"]), 2)
            check = {**pair, "reasons": []}
            motion_rgb.attach(check, frames)
            rgb = check["rgb"]
            self.assertTrue(rgb["clockMatched"] and rgb["pathMatched"])
            self.assertEqual(rgb["framesCompared"], 21)
            self.assertEqual(rgb["pixelsPerHalf"], 727218)
            self.assertEqual(rgb["framesDifferent"], different)
            self.assertEqual(rgb["maxChangedPixels"], peak)
            self.assertEqual(check["outcome"], "failed" if different else "passed")
            # The pre-roll and tail may show identical stills. They cannot
            # substitute for the exact first or last tick required by Watch.
            self.assertEqual(frames[0]["timesMs"][-1], pair["points"][0][0])
            self.assertEqual(frames[-1]["timesMs"][0], pair["points"][-1][0])
            for edited in (
                [{**frames[0], "count": 1, "timesMs": frames[0]["timesMs"][:1]}, *frames[1:]],
                [*frames[:-1], {**frames[-1], "count": 1, "timesMs": frames[-1]["timesMs"][1:]}],
                [{**frames[0], "incomplete": True}, *frames[1:]],
                [{**f, "timesMs": [t + 0.1 for t in f["timesMs"]]} for f in frames],
            ):
                check = {**pair, "reasons": []}
                motion_rgb.attach(check, edited)
                self.assertTrue(check["rgb"]["pathMatched"])
                self.assertFalse(check["rgb"]["clockMatched"])
                self.assertIn("rgb-clock", check["reasons"])
                self.assertEqual(check["outcome"], "failed" if different else "inconclusive")

    def test_ios_layer_schema_rejects_invalid_clocks_and_cross_platform_reuse(self):
        source = LAYERS / "match-frames.json"
        data = json.loads(source.read_bytes())
        key = data["recordingId"]
        with self.assertRaises(Failure):
            motion_rgb.load(source, key, "android")
        path = self.root / "invalid.json"
        times = data["timesMs"]
        for edit in (
            {"incomplete": 0},
            {"timesMs": times[1:]},
            {"timesMs": [True, *times[1:]]},
            {"timesMs": [times[1], *times[1:]]},
            {"timesMs": [*times, 90000]},
            {"region": [0, 708, 1200, 1200]},
            {"images": [{**data["images"][0], "count": 29}]},
        ):
            write_json(path, {**data, **edit})
            with self.assertRaises(Failure):
                motion_rgb.load(path, key, "ios")

    def test_bounded_frames_without_timestamps_and_consecutive_duplicates(self):
        path = self.root / "stream.gz"
        w, h, row, size = motion_rgb.WIDTH, motion_rgb.HEIGHT, motion_rgb.ROW, motion_rgb.SIZE
        header = motion_rgb.HEADER.pack(size + 16, w, h, row, 3)
        blank = bytes(size)
        pixel = row * motion_rgb.TOP + 18
        changed = blank[:pixel] + b"\x03" + blank[pixel + 1 :]
        path.write_bytes(gzip.compress((header + blank) * 2 + header + changed + header + blank))
        frames = motion_rgb.inspect(path)
        self.assertEqual(
            [(f["count"], f["first"], f["changedPixels"]) for f in frames], [(2, 0, 0), (1, 2, 1), (1, 3, 0)]
        )
        self.assertIsNone(frames[0]["systemY"])
        encoded = self.root / "archive.json"
        write_json(encoded, motion_rgb.archive("a", frames))
        self.assertEqual(motion_rgb.load(encoded, "a"), frames)
        with self.assertRaises(Failure):
            motion_rgb.load(encoded, "other")
        for stream in (
            b"not gzip",
            gzip.compress(b""),
            path.read_bytes()[:-1],
            gzip.compress(header + blank[1:]),
            gzip.compress(header[:-1]),
            gzip.compress(bytes(20) + blank),
        ):
            path.write_bytes(stream)
            with self.assertRaises(Failure):
                motion_rgb.inspect(path)

    def test_bad_evidence_cannot_inject_images_or_be_reused_on_a_different_track(self):
        check, frames = self.check_trace("match")
        path = self.root / "bad.json"
        item = motion_rgb.archive(check["recordingId"], frames)
        for edit in ({"png": "not an image"}, {"png": ""}, {"count": True}, {"count": 100000}, {"count": 0}):
            write_json(path, {**item, "images": [{**item["images"][0], **edit}]})
            with self.assertRaises(Failure):
                motion_rgb.load(path, check["recordingId"])
        for edit in ({"channel": "x"}, {"source": "OnPreDraw"}, {"platform": "ios"}, {"sameFrame": False}):
            with self.assertRaises(Failure):
                motion_rgb.attach({**check, **edit}, frames)

    def test_capture_flags_require_a_live_device_on_the_expected_platform(self):
        out = self.root / "result"
        with contextlib.redirect_stderr(io.StringIO()):
            for args in (
                ["harmony", "--android-rgb"],
                ["ios", "--android-rgb"],
                ["android", "--example", "--android-rgb"],
                ["ios", "--calibrate", "pixel-ms"],
                ["android", "--ios-layer-rgb"],
                ["harmony", "--ios-layer-rgb"],
                ["ios", "--example", "--ios-layer-rgb"],
                ["ios", "--android-rgb", "--ios-layer-rgb"],
                ["android", "--android-rgb", "--ios-start", "warm"],
                ["ios", "--ios-start", "warm"],
                ["ios", "--example", "--paired", "--ios-start", "cold"],
            ):
                with self.assertRaises(SystemExit):
                    system_motion.main([*args, "--out", str(out)])
                self.assertFalse(out.exists())
