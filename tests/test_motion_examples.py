"""Regression from real mobile controls, separate held runs and native-rendered counterexamples."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from simharbor import media_check, motion_compare, motion_fit, motion_native, system_motion
from simharbor.motion_example import Example


class NativeSamples(unittest.TestCase):
    def test_ios_rehearsal_is_outside_the_paired_capture(self):
        host = motion_native.IOS()
        key = "c" * 32
        for start in (None, "cold", "warm"):
            host.paired_start = start
            with (
                patch.object(motion_native, "_harbor", return_value={"recordingId": key}) as call,
                patch("simharbor.devices.load"),
                patch.object(motion_compare, "ios_recording"),
                patch.object(motion_native.time, "sleep"),
            ):
                host.capture("paired-scroll", 1, layers=True)
                host.get_layers(key, Path("capture"))
            steps = []
            for step in call.call_args_list:
                cmd, _, *args = step.args
                if cmd == "call":
                    request = json.loads(args[-1])
                    steps.append((request["name"], request["args"].get("scene")))
                else:
                    steps.append((cmd, args[0] if args else None))
            expected = [("launch", None)] if start else []
            if start == "warm":
                expected.extend([("prepareMotion", "system-scroll"), ("animate", "system-scroll")])
            expected.extend(
                [
                    ("prepareMotion", "paired-scroll"),
                    ("watch", "start"),
                    ("animateLayerPair", None),
                    ("watch", "stop"),
                    ("files", "get"),
                ]
            )
            self.assertEqual(steps, expected)
            self.assertEqual(call.call_args.args[-2], f"Documents/lab-{key}.json")
            self.assertEqual(call.call_args.args[-1].parent, Path.cwd().resolve())

    def test_compact_profile_requires_live_harmony(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.redirect_stderr(io.StringIO()),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            out = Path(tmp) / "result"
            for target in (["android"], ["ios"], ["harmony", "--example"]):
                with self.assertRaises(SystemExit):
                    system_motion.main([*target, "--harmony-compact", "--out", str(out)])
                self.assertFalse(out.exists())
            host = Mock(platform="harmony")
            with (
                patch.object(motion_native, "session", return_value=contextlib.nullcontext(host)) as session,
                patch.object(system_motion, "experiment", return_value={"outcome": "inconclusive"}),
            ):
                code = system_motion.main(["harmony", "--harmony-compact", "--out", str(out)])
            self.assertEqual(code, 3)
            self.assertTrue(session.call_args.kwargs["compact"])
            self.assertEqual(json.loads((out / "run.json").read_bytes())["phoneProfile"], "720x1280-320dpi")

    def test_saved_reference_only_certifies_fresh_video(self):
        device = Mock(platform="ios", screen_method="simctl")
        sample = Example("ios")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(media_check, "available", return_value=True),
            patch.object(motion_native, "session", return_value=contextlib.nullcontext(device)) as host,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            ref = Path(tmp) / "system.json"
            out = Path(tmp) / "trial"
            args = ["ios", "--paired-from", str(ref), "--repeat", "1", "--out", str(out)]
            trace = sample.trace("reference")
            for s in trace["samples"]:
                for key in ("value", "goal"):
                    s[key]["y"] *= -1
            ref.write_text(json.dumps(trace))
            self.assertEqual(system_motion.main(args), 3)
            wrong = json.loads((out / "run.json").read_text())
            self.assertEqual(wrong["reasons"], ["reference-travel"])
            host.assert_not_called()

            def capture(scene, settle, *, screen):
                self.assertEqual(scene, "paired-scroll")
                self.assertEqual(json.loads((screen.parent / "run.json").read_text())["outcome"], "incomplete")
                screen.write_bytes(b"fresh")
                return SimpleNamespace(recording_id="b" * 32)

            device.capture.side_effect = capture
            ref.write_text(json.dumps(sample.trace("reference")))
            for result in ("failed", "passed"):
                out = Path(tmp) / result
                args[-1] = str(out)
                row = {"outcome": result, "reasons": ["peakPx"] if result == "failed" else []}
                with patch("simharbor.motion_paired.inspect", return_value=row):
                    self.assertEqual(system_motion.main(args), int(result == "failed"))
                report = json.loads((out / "run.json").read_text())
                self.assertEqual((report["source"], report["outcome"]), ("paired-from", result))
                self.assertEqual(report["fitOutcome"], "passed")
                self.assertTrue(sample.matches(report["playbackSha256"]))
                self.assertNotIn("traceOutcome", report)
                self.assertEqual(len(report["runs"]), 1)
                self.assertEqual((out / "screen-paired.mp4").read_bytes(), b"fresh")
                self.assertEqual(device.put.call_args.args[0], out / "reference-1/playback.json")
            self.assertEqual(device.capture.call_count, 2)

    def test_offline_report_never_runs_a_mobile_command(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(motion_native, "session", side_effect=AssertionError("real host")),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            out = Path(tmp) / "example"
            code = system_motion.main(["ios", "--example", "--out", str(out)])
            report = json.loads((out / "run.json").read_text())
            self.assertEqual((code, report["source"], report["outcome"]), (0, "example", "passed"))
            self.assertEqual((report["repeats"], report["attemptsPerCapture"]), (1, 1))
            self.assertEqual(len(report["runs"]), 4)
            self.assertIn("离线复算", (out / "index.html").read_text())
            with patch.object(Example, "matches", return_value=False):
                bad = Path(tmp) / "mismatch"
                self.assertEqual(system_motion.main(["ios", "--example", "--out", str(bad)]), 3)
                data = json.loads((bad / "run.json").read_text())
                self.assertEqual(data["reasons"], ["playback-changed"])
                self.assertEqual(len(data["runs"]), 1)

    @unittest.skipUnless(media_check.available(), "FFmpeg unavailable")
    def test_tight_paired_gate_rejects_real_motion_even_when_properties_pass(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            out = Path(tmp) / "sample"
            args = ["ios", "--example", "--paired", "--max-paired-px", "0", "--out", str(out)]
            self.assertEqual(system_motion.main(args), 1)
            data = json.loads((out / "run.json").read_text())
            self.assertEqual(data["traceOutcome"], "passed")
            self.assertEqual(data["outcome"], "failed")
            self.assertEqual(data["paired"]["limits"]["peakPx"], 0)
            self.assertGreater(data["paired"]["overLimitFrames"], 0)
            self.assertEqual(len(data["paired"]["crossings"]), 3)

    @unittest.skipUnless(media_check.available(), "FFmpeg unavailable")
    def test_same_frame_requires_a_shared_timeline_and_measures_all_five_events(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            out = Path(tmp) / "timing"
            cmd = ["ios", "--example", "--same-frame", "--out", str(out)]
            with self.assertRaises(SystemExit):
                system_motion.main(cmd)
            self.assertFalse(out.exists())
            self.assertEqual(system_motion.main([*cmd, "--paired", "--max-paired-px", "1"]), 0)
            report = json.loads((out / "run.json").read_text())["paired"]
            self.assertTrue(report["sameFrame"])
            self.assertEqual(report["timing"]["outcome"], "passed")
            self.assertEqual(report["timing"]["maxFrameDifference"], 0)
            self.assertEqual(len(report["crossings"]), 3)

    @unittest.skipUnless(media_check.available(), "FFmpeg unavailable")
    def test_pixel_identity_is_stricter_than_following_the_system(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            out = Path(tmp) / "pixels"
            cmd = ["android", "--example", "--exact-pixels", "--out", str(out)]
            with self.assertRaises(SystemExit):
                system_motion.main(cmd)
            self.assertFalse(out.exists())
            self.assertEqual(system_motion.main([*cmd, "--paired"]), 1)
            data = json.loads((out / "run.json").read_text())
            report = data["paired"]
            self.assertTrue(report["exactPixels"])
            self.assertEqual(data["traceOutcome"], "passed")
            self.assertEqual(report["centerOutcome"], "passed")
            self.assertEqual(report["reasons"], ["different-pixels"])
            self.assertGreater(report["pixels"]["framesDifferent"], 0)
            self.assertEqual(report["pixels"]["framesCompared"], len(report["pixels"]["samples"]))

    @unittest.skipUnless(media_check.available(), "FFmpeg unavailable")
    def test_archived_videos_are_checked_from_pixels(self):
        for platform in ("ios", "android", "harmony"):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as tmp:
                result = Example(platform).paired(Path(tmp))
                self.assertEqual(result["outcome"], "passed", result["reasons"])
                self.assertLessEqual(result["peakPx"], result["limits"]["peakPx"])
                self.assertGreaterEqual(len(result["points"]), 8)

    def test_sampled_control_and_fresh_render_match_but_linear_control_does_not(self):
        path = Path(__file__).resolve().parents[1] / "examples/MotionLab/traces"
        limits = motion_fit.limits_for("y", max_gap_ms=25)
        for platform in ("ios", "android", "harmony"):
            with self.subTest(platform=platform):
                inputs = {
                    label: motion_compare._read(path / platform / (label + ".json"), platform)
                    for label in ("system", "repeat", "replay", "linear")
                }
                self.assertEqual(len({trace["recordingId"] for trace in inputs.values()}), 4)
                native = inputs.pop("system")
                fit, table = motion_fit.evaluate(native, None, "y", limits)
                self.assertEqual(fit["outcome"], "passed", fit["reasons"])
                self.assertEqual(fit["reference"]["delta"], -160)
                self.assertGreaterEqual(len(table["progress"]), 121)
                self.assertGreater(fit["model"]["holdout"]["count"], 0)
                self.assertEqual(
                    fit["model"]["crossValidation"]["count"],
                    fit["model"]["training"]["count"] - 2,
                )
                for label, trace in inputs.items():
                    check, unused = motion_fit.evaluate(native, trace, "y", limits)
                    self.assertIsNone(unused)
                    self.assertLessEqual(check["errors"]["distance"], limits["distance"])
                    if label == "linear":
                        self.assertEqual(check["outcome"], "failed")
                        self.assertIn("curve", check["reasons"])
                    else:
                        self.assertEqual(check["outcome"], "passed", (label, check["reasons"]))
