"""Regression examples driven by the shared design, judged by the separately reviewed baseline."""

import json
import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from simharbor import motion_compare as motion
from simharbor.errors import Failure

DESIGN = json.loads((Path(__file__).resolve().parents[1] / "examples/MotionLab/motion.json").read_text())


def sample(platform, scene="sheet", node="lab-sheet", **changes):
    spec = {**DESIGN, **changes}
    unit, source = motion.PLATFORMS[platform]
    rows = []
    for i in range(-1, 22):
        progress = min(1, max(i / 20, 0))
        y = spec["travel"]
        if scene == "sheet-wrong-way":
            at, turn = spec["reverseAt"], spec["reverseY"]
            y = turn * progress / at if progress <= at else turn + (y - turn) * (progress - at) / (1 - at)
        else:
            lag = scene == "pair-drift" and node == "lab-pair-b"
            easing = spec["pairLagEasing" if lag else "easing"]
            y *= progress ** (2 if easing == "quadratic" else 1)
        value = {
            "x": 200,
            "y": 300 + y,
            "w": spec["cardWidth" if node == "lab-sheet" else "pairWidth"],
            "h": spec["height"],
            "opacity": 1,
            "rotation": 0,
        }
        rows.append(
            {"t": (i + 1) * spec["durationMs"] / 20, "value": value, "goal": value, "held": False, "missed": 0}
        )
    trace = {
        "format": motion.FORMAT,
        "platform": platform,
        "node": node,
        "recordingId": "a" * 32,
        "unit": unit,
        "source": source,
        "reason": "stopped",
        "truncated": False,
        "partial": False,
        "samples": rows,
    }
    return motion.validate_trace(trace, platform)


def trio(*args, **kwargs):
    return {p: sample(p, *args, **kwargs) for p in motion.PLATFORMS}


class MotionBootTests(unittest.TestCase):
    def test_managed_device_waits_for_bundle_manager_only(self):
        script = Path(__file__).resolve().parents[1] / "scripts/motion-live"
        wait = runpy.run_path(str(script))["wait_for_harmony"]
        device = Mock()
        cold = Failure("HDC_ERROR", "bundle manager starting")
        device.status.side_effect = [cold, Failure("BUNDLE_LIST", "empty"), {"installed": False}]
        with patch("time.sleep") as sleep:
            wait(device)
            self.assertEqual(sleep.call_count, 2)
        for error in (Failure("INVALID_ARGUMENT", "changed identity"), cold):
            device.status.side_effect = error
            with patch("time.monotonic", side_effect=[0, 181]), patch("time.sleep") as sleep:
                with self.assertRaises(Failure) as exc:
                    wait(device)
                self.assertIs(exc.exception, error)
                sleep.assert_not_called()


class MotionBaselineTests(unittest.TestCase):
    def test_design_matches_reviewed_reference(self):
        for name, value in motion.BASELINE["appearance"].items():
            self.assertEqual(DESIGN[name], value, name)
        self.assertEqual(DESIGN["durationMs"], motion.BASELINE["durationMs"])
        for scene, targets in motion.BASELINE["scenes"].items():
            for node in targets:
                with self.subTest(scene=scene, node=node):
                    r = motion.compare_traces(trio(scene, node), baseline=scene)
                    self.assertEqual(r["outcome"], "passed")
                    for check in r["baseline"]["checks"].values():
                        self.assertAlmostEqual(check["expectedDelta"], DESIGN["travel"])
                        self.assertLess(check["errors"]["curve"], 0.003)

    def test_common_regressions_pass_pairwise_but_fail_against_design(self):
        for key, value, error in [
            ("durationMs", 1000, "durationMs"),
            ("travel", 130, "travel"),
            ("cardWidth", 152, "size"),
            ("easing", "quadratic", "curve"),
        ]:
            with self.subTest(case=key):
                traces = trio(**{key: value})
                self.assertEqual(motion.compare_traces(traces)["outcome"], "passed")
                report = motion.compare_traces(traces, baseline="sheet", durationMs=999, curve=1)
                self.assertEqual(report["outcome"], "failed")
                for check in report["baseline"]["checks"].values():
                    self.assertIn(error, check["reasons"])

    def test_bad_reference_or_wrong_target_cannot_be_selected(self):
        for params in (
            {"baseline": "../foo"},
            {"baseline": "pair"},
            {"baseline": []},
            {"baseline": "sheet", "channel": "x"},
        ):
            with self.assertRaises(Failure):
                motion.compare_traces(trio(), **params)

    def test_incomplete_evidence_does_not_hide_a_known_failure(self):
        traces = trio()
        traces["ios"]["partial"] = True
        self.assertEqual(motion.compare_traces(traces, baseline="sheet")["outcome"], "inconclusive")
        traces["android"] = sample("android", durationMs=1000)
        r = motion.compare_traces(traces, baseline="sheet")
        self.assertEqual(r["outcome"], "failed")
        self.assertEqual(r["baseline"]["checks"]["ios"]["outcome"], "inconclusive")
        self.assertEqual(r["baseline"]["checks"]["android"]["outcome"], "failed")
