"""The stock suite owns all inputs. Never replay a partial split or accept an empty preview."""

import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from simharbor import cloud_cutleaf as case
from simharbor import cloud_debug, cloud_jobs, cloud_preview
from simharbor.common import parse_json
from simharbor.errors import Failure
from simharbor.flows import validate_steps
from simharbor.pngcodec import write_png


class ScenarioTests(unittest.TestCase):
    def test_harmony_paused_grade_waits_for_completed_render_even_after_redo(self):
        folder = Path(__file__).resolve().parents[1] / "examples/cloud"
        spec = cloud_jobs.validate(parse_json((folder / "harmony-still.json").read_bytes()))
        self.assertEqual(spec["kind"], "harmony")
        steps = spec["steps"]
        targets = [s["args"]["target"] for s in steps]
        self.assertEqual(targets[-1], "player_graded_still")
        self.assertGreaterEqual(targets.count("player_graded_still"), 3)
        self.assertTrue(all(s["op"] == "ui.wait" for s in steps if s["args"]["target"] == "player_graded_still"))
        self.assertLess(targets.index("edit_undo"), targets.index("edit_redo"))
        amber = dict(case.scenario("harmony", cloud_jobs.AMBER_SUITES["4:5"]))
        self.assertEqual(amber["timeline"][-1], steps[-1])

    def test_color_examples_exercise_the_five_looks_and_all_three_levels(self):
        folder = Path(__file__).resolve().parents[1] / "examples/cloud"
        for kind in cloud_jobs.MOBILE:
            spec = cloud_jobs.validate(parse_json((folder / f"{kind}-grade.json").read_bytes()))
            self.assertEqual(spec["kind"], kind)
            self.assertTrue(spec["debug"])
            steps = spec["steps"]
            taps = [s["args"]["target"].replace("_", ".") for s in steps if s["op"] == "ui.tap"]
            self.assertEqual(
                [name for name in taps if name.startswith("filter.")],
                ["filter.mono", "filter.vivid", "filter.original", "filter.fade", "filter.amber"],
            )
            self.assertEqual(taps[-3:], ["edit.undo", "edit.redo", "edit.export"])
            levels = [
                (s["args"]["target"].replace("_", "."), int(s["args"]["label"]))
                for s in steps
                if s["op"] == "ui.wait" and s["args"]["target"].startswith("adjust")
            ]
            self.assertEqual(
                levels,
                [
                    ("adjust.brightness.value", 10),
                    ("adjust.contrast.value", -10),
                    ("adjust.saturation.value", 20),
                    ("adjust.saturation.value", 10),
                    ("adjust.saturation.value", 20),
                ],
            )

    def test_branch_job_examples_run_the_complete_speed_scenario_and_debugger(self):
        folder = Path(__file__).resolve().parents[1] / "examples/cloud"
        for kind in cloud_jobs.MOBILE:
            with self.subTest(kind=kind):
                spec = cloud_jobs.validate(parse_json((folder / f"{kind}-speed.json").read_bytes()))
                self.assertEqual(spec["kind"], kind)
                self.assertEqual(spec["subdir"], kind)
                self.assertTrue(spec["debug"])
                self.assertFalse(spec["offline"])
                expected = dict(case.scenario(kind))["speed"]
                for step in expected:
                    if step["op"] == "ui.wait":
                        step["args"]["timeoutMs"] = 15000
                self.assertEqual(spec["steps"], expected)
                self.assertEqual(len(expected), 8)
                self.assertEqual(sum(step["op"] == "ui.wait" for step in expected), 4)

    def test_portable_steps_and_all_same_time_targets(self):
        for kind in cloud_jobs.MOBILE:
            phases = case.scenario(kind)
            self.assertEqual([key for key, _ in phases], ["speed", "timeline", "export"])
            for _, steps in phases:
                if kind == "ios":
                    validate_steps(steps, acceptance=True)
                else:
                    cloud_jobs._steps(steps)
            labels = [s["args"].get("label") for _, steps in phases for s in steps]
            self.assertEqual(
                [v for v in labels if v and v.startswith("00:")],
                ["00:08.00", "00:10.67", "00:06.40", "00:04.57", "00:08.00", "00:07.50", "00:03.75", "00:02.00"],
            )

    def test_mismatched_copy_rejected_before_the_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in case.SOURCES:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(b"custom video")
            with self.assertRaises(Failure) as caught:
                case.preflight(root)
            self.assertEqual(caught.exception.code, "SOURCE_MISMATCH")

    def setUp(self):
        self.events, self.files, self.report = [], {}, {}
        self.probe = Mock(side_effect=self.probe_split)

    def probe_split(self):
        self.events.append("debugger split")
        return {"backend": "lldb-dap", "frames": [{"name": "split"}], "resumed": True, "detached": True}

    def drive(self, steps):
        self.events.extend(step["args"].get("target") for step in steps if step["op"] == "ui.tap")
        return {"steps": steps, "assertions": sum(s["op"] != "ui.tap" for s in steps)}

    def run_app(self, fresh=True, suite=cloud_jobs.CUTLEAF, actual_width=None):
        crop = cloud_jobs.CROPS[suite]

        def read(phase):
            if phase == "speed":
                return {"speedPercent": 175, "durationMs": 4571}
            return {
                "speedPercent": 200,
                "parts": 2,
                "durationMs": 3750,
                "brightness": 0 if crop.mono else 10,
                "mono": int(crop.mono),
                "filter": crop.look,
                "contrast": 0 if crop.mono else -10,
                "saturation": 0 if crop.mono else 20,
                "square": int(crop.width == crop.height),
                "cropRatioMilli": int(crop.width / crop.height * 1000 + 0.5),
                "exports": 1,
            }

        movie = {"width": actual_width or crop.width, "height": crop.height}
        with patch.object(
            case.media_check, "check", return_value={"passed": True, "checks": {}, "media": movie}
        ) as check:
            case._exercise(
                "ios",
                self.report,
                self.files,
                drive=self.drive,
                capture=lambda: b"png",
                state=read,
                pull=lambda path: path.write_bytes(b"video"),
                fresh=lambda: fresh,
                debug_split=self.probe,
                suite=suite,
            )
            self.assertEqual(check.call_args.kwargs["ratio"], crop.ratio)
            self.assertEqual(check.call_args.kwargs["mono"], crop.mono)
            self.assertNotEqual(check.call_args.kwargs["color"], crop.mono)

    def test_amber_scenario_is_valid_on_all_providers_and_really_redoes_saturation(self):
        suite = cloud_jobs.AMBER_SUITES["4:5"]
        for kind in cloud_jobs.MOBILE:
            for _, steps in case.scenario(kind, suite):
                if kind == "ios":
                    validate_steps(steps, acceptance=True)
                else:
                    cloud_jobs._steps(steps)
            taps = [
                step["args"]["target"].replace("_", ".")
                for step in dict(case.scenario(kind, suite))["timeline"]
                if step["op"] == "ui.tap"
            ]
            self.assertIn("filter.amber", taps)
            self.assertNotIn("filter.mono", taps)
            self.assertEqual(
                taps[-6:],
                [
                    "adjust.saturation.plus",
                    "adjust.saturation.plus",
                    "edit.undo",
                    "edit.redo",
                    "tool.speed",
                    "speed.2x",
                ],
            )
        self.run_app(suite=suite)
        self.assertEqual(self.report["acceptance"]["state"]["saturation"], 20)

    def test_presets_match_native_buttons_and_stock_output(self):
        folder = Path(__file__).resolve().parents[1] / "examples/cloud"
        for kind in cloud_jobs.MOBILE:
            spec = cloud_jobs.validate(parse_json((folder / f"{kind}-crop.json").read_bytes()))
            self.assertEqual(spec["kind"], kind)
            self.assertTrue(spec["debug"])
            wide = "landscape" if kind == "ios" else "wide"
            for ratio, slug in (
                ("4:5", "feed"),
                ("4:3", "classic"),
                ("9:16", "portrait"),
                ("16:9", wide),
                ("1:1", "square"),
            ):
                suite = cloud_jobs.CROP_SUITES[ratio]
                key = ("crop." if kind == "ios" else "crop_") + slug
                tap = {"op": "ui.tap", "args": {"target": key}}
                self.assertIn(tap, spec["steps"])
                self.assertIn(tap, dict(case.scenario(kind, suite))["timeline"])
        self.run_app(suite=cloud_jobs.CROP_SUITES["4:5"])
        self.assertIn("crop.feed", self.events)
        self.assertEqual(self.report["acceptance"]["state"]["cropRatioMilli"], 800)
        with self.assertRaises(Failure) as caught:
            self.run_app(suite=cloud_jobs.CROP_SUITES["4:3"], actual_width=720)
        self.assertEqual(caught.exception.code, "MEDIA_MISMATCH")
        self.assertFalse(caught.exception.details["checks"]["dimensions"])
        self.assertEqual(caught.exception.details["expectedSize"], [960, 720])
        self.assertEqual(caught.exception.details["actualSize"], [720, 720])

    def test_breakpoint_owns_only_tap_and_keeps_all_assertions(self):
        self.run_app()
        self.assertNotIn("tool.split", self.events)
        self.assertEqual(self.events.count("debugger split"), 1)
        self.assertEqual(self.report["flow"], {"steps": 31, "assertions": 13})
        self.assertEqual(self.report["phase"], "verified")
        self.assertEqual(parse_json(self.files["debug.json"])["frames"], [{"name": "split"}])

    def test_failed_debug_never_replays_a_tap(self):
        self.probe.side_effect = Failure("NOT_HIT", "No breakpoint.", 1)
        with self.assertRaises(Failure) as caught:
            self.run_app()
        self.assertEqual(caught.exception.details["stage"], "debug")
        self.probe.assert_called_once()
        self.assertNotIn("tool.split", self.events)
        self.assertNotIn("edit.export", self.events)

    def test_existing_movie_is_never_accepted(self):
        with self.assertRaises(Failure) as caught:
            self.run_app(fresh=False)
        self.assertEqual(caught.exception.code, "STALE_MOVIE")
        self.assertNotIn("edit.export", self.events)

    def test_harmony_requires_actual_playback_advance(self):
        device = Mock(bundle="dev.simharbor.cutleaf")
        device._command.side_effect = ['{"seq":9,"previewReady":true,"previewPositionMs":0}'] * 2
        with (
            patch.object(case, "_exercise", side_effect=lambda *a, **kw: kw["state"]("export")),
            patch.object(case.time, "monotonic", side_effect=[0, 1, 20]),
            patch.object(case.time, "sleep"),
        ):
            with self.assertRaises(Failure) as caught:
                case.harmony(device, {}, self.files, None)
        self.assertEqual(caught.exception.code, "PLAYBACK_FAILED")
        device.interact.assert_called_once_with("ui.tap", {"target": "export_play"})
        self.assertNotIn("state.json", self.files)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = Path(d.name)

    def test_actual_colors_not_just_state_or_black_frames(self):
        blue = bytes([10, 50, 200])
        light = bytes([175, 175, 175])
        dark = bytes([55, 55, 55])

        def image(path, left, right, strip=None):
            monitor = ((left * 120) + (right * 120)) * 250
            a, b = strip or (left, left)
            row = (a + right) * 60 + (b + right) * 60
            write_png(self.folder / path, 240, 500, monitor + row * 250)

        image("screen.png", blue, light)
        for a, b, expected in ((dark, light, True), (blue, light, False), (dark, dark, False)):
            image("timeline.png", a, b)
            self.assertEqual(cloud_preview.analyze(self.folder)["passed"], expected)
            self.assertFalse(cloud_preview.analyze(self.folder, mono=False)["passed"])
        amber = bytes([164, 98, 21])
        for left, right in ((amber, amber), (amber, blue), (blue, amber)):
            image("timeline.png", amber, light, (left, right))
            result = cloud_preview.analyze(self.folder, mono=False)
            self.assertEqual(result["passed"], left == right == amber)
            self.assertLess(result["sourceRedBlue"][0], 0)
            self.assertGreater(result["timelineRedBlue"][0], 8)
        image("timeline.png", blue, light, (amber, amber))
        self.assertFalse(cloud_preview.analyze(self.folder, mono=False)["passed"])
        for strip in ((blue, dark), (dark, blue), (light, dark)):
            image("timeline.png", dark, light, strip)
            result = cloud_preview.analyze(self.folder)
            self.assertEqual(result["timelineChroma"], 0)
            self.assertFalse(result["filmstrip"])
            self.assertFalse(result["passed"])
        (self.folder / "timeline.png").write_bytes(b"bad")
        with self.assertRaises(Failure):
            cloud_preview.analyze(self.folder)

    def test_java_split_is_pinned_and_omits_local_values(self):
        source = self.folder / "app/src/main/java/dev/simharbor/cutleaf/Project.java"
        source.parent.mkdir(parents=True)
        source.write_text("Project split() {\nnext.set(selected, new Clip(clip.source, clip.in, cut));\n}")
        device = Mock(state={"project": str(self.folder)})
        hit = {
            "hit": True,
            "resumed": True,
            "forwardRemoved": True,
            "pid": 42,
            "frames": [{"class": "dev.simharbor.cutleaf.Project", "method": "split", "line": 2}],
            "numbers": [{"name": "cut", "value": 4000}],
        }
        with contextlib.ExitStack() as stack:
            run = stack.enter_context(patch("simharbor.android_debug.debug", return_value=hit))
            who = stack.enter_context(patch("simharbor.android_debug.identity", return_value=("42", "10002")))
            observed = cloud_debug.android_split(device)
            run.assert_called_once_with(device, "dev.simharbor.cutleaf.Project:2", "tool_split")
            self.assertEqual(observed["variables"], 1)
            self.assertNotIn("4000", str(observed))
            self.assertNotIn(str(self.folder), str(observed))
            who.return_value = ("43", "10002")
            with self.assertRaises(Failure):
                cloud_debug.android_split(device)
