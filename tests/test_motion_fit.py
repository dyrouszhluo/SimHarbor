import contextlib
import io
import json
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from simharbor import cli, motion_compare, motion_curve, motion_fit, system_motion
from simharbor.common import write_json
from simharbor.errors import Failure
from tests.base import Case


def trace(
    key="a",
    family="cosine",
    params=None,
    *,
    platform="ios",
    step=16,
    n=24,
    distance=-160,
    offset=500,
    channel="y",
):
    unit, source = motion_compare.PLATFORMS[platform]
    samples = []
    for i in range(-2, n + 3):
        value = motion_curve.value(family, params or {}, i / n)
        geometry = {
            "x": 10,
            "y": 220,
            "w": 100,
            "h": 20,
            "opacity": 1,
            "rotation": 0,
            channel: offset + distance * value,
        }
        samples.append({"t": (i + 2) * step, "value": geometry, "goal": None, "held": False, "missed": 0})
    return {
        "format": motion_compare.FORMAT,
        "platform": platform,
        "unit": unit,
        "source": source,
        "reason": "stopped",
        "recordingId": key * 32,
        "node": "card",
        "partial": False,
        "truncated": False,
        "samples": samples,
    }


class TimingModels(unittest.TestCase):
    def test_fit_known_families_and_retain_overshoot(self):
        models = {
            "linear": {},
            "cosine": {},
            "smoothstep": {},
            "ease-in": {"power": 2.4},
            "ease-out": {"power": 1.89},
            "exponential": {"decay": 4.4},
            "viscous": {"decay": 6.37},
            "pulse-response": {"decay": 6.37, "drive": 0.32},
            "spring": {"omega": 11, "dampingRatio": 0.4},
            "cubic-bezier": {"x1": 0.24, "y1": -0.09, "x2": 0.6, "y2": 1.09},
        }
        self.assertEqual(set(models), set(motion_curve.FAMILIES))
        for family, params in models.items():
            with self.subTest(family=family):
                data = [(i / 24, motion_curve.value(family, params, i / 24)) for i in range(25)]
                result = motion_curve.fit(data)
                best = result["selected"]
                self.assertEqual(best["family"], family)
                self.assertLess(best["holdout"]["maxAbs"], 1e-5)
                self.assertEqual(best["training"]["count"] + best["holdout"]["count"], len(data))
                table = motion_curve.render(best, 121)
                self.assertEqual([table[0], table[-1]], [0, 1])
                if family == "spring":
                    self.assertGreater(max(table), 1.2)
                    self.assertAlmostEqual(best["parameters"]["dampingRatio"], 0.4, places=5)

    def test_validation_points_never_train_or_choose_a_function(self):
        points = [(i / 24, (i / 24) ** 2) for i in range(25)]
        a = motion_curve.fit(points)
        for i in a["heldIndices"]:
            points[i] = (points[i][0], 0.9)
        b = motion_curve.fit(points)
        for x, y in zip(a["candidates"], b["candidates"]):
            self.assertEqual(
                [x[k] for k in ("family", "parameters", "score", "training")],
                [y[k] for k in ("family", "parameters", "score", "training")],
            )
        self.assertGreater(b["selected"]["holdout"]["maxAbs"], 0.5)

    def test_elapsed_time_integral_uses_both_knot_sets_and_holds_the_shorter_motion(self):
        left = {"points": [[0, 0], [6, 3], [10, 5]], "durationMs": 10, "delta": 5}
        right = {"points": [[0, 0], [3, 5], [5, 5]], "durationMs": 5, "delta": 5}
        report = motion_fit._errors(left, right)
        self.assertEqual(report["peak"], 3.5)
        self.assertEqual(report["peakMs"], 3)
        self.assertAlmostEqual(report["rmse"], 3.5 / math.sqrt(3))
        self.assertAlmostEqual(report["normalizedPeak"], 0.4)
        self.assertEqual(motion_fit._errors(right, left), report)


class FitCLI(Case):
    def test_summary_is_portable_and_escapes_arbitrary_evidence_text(self):
        sample = {"outcome": "inconclusive", "reasons": ["</script><script>injected()</script>"]}
        system_motion.publish(self.root, sample)
        html = (self.root / "index.html").read_text()
        self.assertNotIn("__RUN_JSON__", html)
        self.assertNotIn(sample["reasons"][0], html)
        self.assertEqual(json.loads((self.root / "run.json").read_text()), sample)

    def test_sparse_movie_does_not_turn_a_trace_pass_into_a_screen_pass(self):
        result = {"outcome": "passed", "features": {"durationMs": 200}, "reasons": []}
        device = SimpleNamespace(platform="ios", node="card", capture=lambda *args, **kwargs: object())
        with (
            patch.object(motion_compare, "trace", return_value=trace()),
            patch("simharbor.motion_pixels.inspect", return_value={}),
            patch("simharbor.motion_pixels.compare", return_value={"outcome": "inconclusive"}),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            system_motion.screen_pair(device, self.root, result)
        self.assertEqual(result["traceOutcome"], "passed")
        self.assertEqual(result["outcome"], "inconclusive")
        self.assertEqual(result["reasons"], ["screen"])

    def test_screen_error_keeps_independent_measurements_without_retrying_input(self):
        for status in ("passed", "inconclusive", "failed"):
            result = {"outcome": status, "features": {"durationMs": 200}, "reasons": []}
            with (
                patch.object(
                    system_motion, "_record_screens", side_effect=Failure("APP_NOT_FOREGROUND", "private path")
                ) as capture,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                system_motion.screen_pair(object(), self.root, result)
            capture.assert_called_once()
            self.assertEqual(result["traceOutcome"], status)
            self.assertEqual(result["outcome"], "failed" if status == "failed" else "inconclusive")
            self.assertEqual(result["screenFailure"], {"code": "APP_NOT_FOREGROUND"})
            self.assertNotIn("private path", json.dumps(result))

    def run_command(self, *args):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            code = cli.main([str(x) for x in args])
        result = json.loads(stream.getvalue())
        return code, result["data"] if result["ok"] else result["error"]

    def ref(self, key="a", *args, **options):
        path = self.root / (key + ".json")
        write_json(path, trace(key, *args, **options))
        return path

    def test_fit_exports_data_only_table_and_a_safe_report(self):
        path = self.ref()
        raw = json.loads(path.read_text())
        raw["node"] = "</script><script>run()</script>"
        write_json(path, raw)
        out = self.root / "fit"
        code, data = self.run_command("motion-fit", path, "--out", out)
        self.assertEqual(code, 0)
        self.assertEqual(data["model"]["family"], "cosine")
        self.assertEqual(len(data["files"]), 6)
        self.assertNotIn(raw["node"], (out / "index.html").read_text())
        self.assertNotIn("__MOTION_JSON__", (out / "index.html").read_text())
        playback = json.loads((out / "playback.json").read_text())
        self.assertEqual(set(playback), {"format", "durationMs", "progress"})
        self.assertEqual(playback["durationMs"], 384)
        self.assertEqual(len(playback["progress"]), 121)
        self.assertAlmostEqual(playback["progress"][60], 0.5)
        report = json.loads((out / "fit.json").read_text())
        self.assertEqual(report["reference"]["delta"], -160)
        self.assertEqual(report["candidate"]["platform"], "function")
        self.assertEqual(
            [x for x, _ in report["candidate"]["points"]], [x for x, _ in report["reference"]["points"]]
        )
        self.assertEqual(self.run_command("motion-fit", path, "--out", out)[1]["code"], "ALREADY_EXISTS")
        self.assertEqual(
            self.run_command("motion-fit", path, "--family", "linear", "--out", self.root / "forced")[0], 1
        )

    def test_same_direction_and_normalized_curve_cannot_hide_speed_or_distance_mismatch(self):
        path = self.ref()
        cases = [
            ({"offset": 240, "n": 48, "step": 8}, set()),
            ({"step": 17}, {"durationMs", "peak"}),
            ({"distance": -158}, {"distance"}),
            ({"distance": 160}, {"direction", "peak", "curve"}),
        ]
        for i, (options, failed) in enumerate(cases):
            code, report = self.run_command(
                "motion-verify", path, self.ref("b", **options), "--out", self.root / str(i)
            )
            self.assertEqual(code, int(bool(failed)))
            self.assertEqual(set(report["reasons"]), failed)
            if "step" in options and "n" not in options:
                self.assertLess(report["errors"]["normalizedPeak"], 1e-10)
                self.assertGreater(report["errors"]["peak"], 4)

    def test_gaps_stationary_false_start_and_interrupted_cannot_be_accepted(self):
        reference = self.ref()
        for i, mode in enumerate(
            ("partial", "truncated", "reason", "empty", "missed", "tail", "leading", "gap", "short", "null")
        ):
            raw = trace("b")
            rows = raw["samples"]
            if mode in ("partial", "truncated"):
                raw[mode] = True
            elif mode == "reason":
                raw["reason"] = "background"
            elif mode == "empty":
                raw["samples"] = []
            elif mode == "missed":
                rows[4]["missed"] = 1
            elif mode == "null":
                rows[4]["value"] = None
            elif mode == "leading":
                raw["samples"] = rows[2:]
            elif mode == "tail":
                raw["samples"] = rows[:-2]
            elif mode == "gap":
                del rows[5:9]
            else:
                raw = trace("b", n=5)
            path = self.root / "test.json"
            write_json(path, raw)
            for cmd, files in (("motion-fit", [path]), ("motion-verify", [reference, path])):
                out = self.root / (cmd + str(i))
                code, r = self.run_command(cmd, *files, "--out", out)
                self.assertEqual((code, r.get("outcome")), (3, "inconclusive"), (mode, cmd, r))
                self.assertTrue(r["reasons"])
                self.assertFalse((out / "playback.json").exists())
                self.assertFalse((out / "index.html").exists())

    def test_malformed_and_self_comparisons_are_rejected_before_creating_evidence(self):
        a = self.ref()
        b = self.ref("b", platform="android")
        out = self.root / "result"
        for argv in (
            ("motion-verify", a, a),
            ("motion-verify", a, b),
            ("motion-fit", a, "--peak", "nan"),
            ("motion-verify", a, a, "--duration-ms", "-1"),
            ("motion-fit", a, "--max-gap-ms", "0"),
        ):
            self.assertEqual(self.run_command(*argv, "--out", out)[0], 2)
            self.assertFalse(out.exists())
        for key, value in (("source", "unknown"), ("platform", []), ("unit", "bogus")):
            write_json(a, {**trace(), key: value})
            self.assertEqual(self.run_command("motion-fit", a, "--out", out)[0], 2)
        a.write_bytes(b"x" * (2 * 1024**2 + 1))
        self.assertEqual(self.run_command("motion-fit", a, "--out", out)[0], 2)

    def test_opacity_is_not_measured_in_logical_pixels(self):
        a = self.ref(channel="opacity", offset=1, distance=-0.8)
        b = self.ref("b", channel="opacity", offset=1, distance=-0.7)
        code, report = self.run_command(
            "motion-verify", a, b, "--channel", "opacity", "--out", self.root / "alpha"
        )
        self.assertEqual(code, 1)
        self.assertEqual(report["unit"], "ratio")
        self.assertEqual(report["limits"]["peak"], 0.02)
        self.assertEqual(report["limits"]["distance"], 0.01)

    def test_legacy_harmony_source_survives_import(self):
        data = trace(platform="harmony")
        data["source"] = "Animator.onFrame"
        path = self.root / "old.json"
        write_json(path, data)
        self.assertEqual(motion_compare._read(path)["source"], data["source"])

    def test_end_to_end_retries_only_incomplete_and_keeps_actual_failures(self):
        base = trace()
        missing = {**trace("b"), "truncated": True}
        samples = iter((missing, base, trace("c"), trace("d", "linear"), trace("e", "linear"), trace("f")))
        scenes = []

        def capture(scene, settle):
            scenes.append(scene)
            raw = next(samples)
            return SimpleNamespace(recording_id=raw["recordingId"], raw=raw)

        def install(play):
            self.assertEqual(len(scenes), 2)
            self.assertEqual(json.loads(play.read_text())["format"], "simharbor-playback/v1")

        device = SimpleNamespace(capture=capture, put=install, node="card", platform="ios")
        limits = {"durationMs": 20, "peak": 2, "distance": 1, "curve": 0.03, "maxGapMs": 25}
        with (
            patch.object(motion_compare, "trace", lambda rec, platform, node: rec.raw),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            report = system_motion.experiment(device, self.root, limits, 2, 3)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reasons"], ["reproduction"])
        self.assertEqual(
            [r["outcome"] for r in report["runs"]],
            ["inconclusive", "passed", "passed", "failed", "failed", "passed"],
        )
        self.assertEqual(scenes, ["system-scroll"] * 3 + ["linear-scroll", "fitted-scroll", "fitted-scroll"])
