import json
from unittest.mock import patch

from simharbor import animation, cli, motion_compare
from simharbor.common import write_json
from tests.base import Case
from tests.test_animation_watch import KEY, NAME, data, recording


class ComparisonTests(Case):
    def setUp(self):
        super().setUp()
        self.parser = cli.parser()
        self.inputs = {platform: self.root / (platform + ".json") for platform in motion_compare.PLATFORMS}
        for platform in self.inputs:
            self.evidence(platform)

    def evidence(self, platform, values=(0, 0, 40, 80, 120, 160, 160), step=20, offset=0, **attrs):
        unit, source = motion_compare.PLATFORMS[platform]
        rows = []
        for i, v in enumerate(values):
            y = v + offset
            geometry = {"x": 22, "y": y, "w": 10, "h": 20, "opacity": 1, "rotation": 0}
            rows.append({"t": i * step, "goal": geometry, "value": geometry, "held": False, "missed": 0})
        report = {
            "format": motion_compare.FORMAT,
            "platform": platform,
            "unit": unit,
            "source": source,
            "recordingId": KEY,
            "reason": "stopped",
            "node": NAME,
            "truncated": False,
            "partial": False,
            "samples": rows,
        }
        write_json(self.inputs[platform], {**report, **attrs})

    def run_compare(self, *args):
        argv = ["motion-compare"]
        for key, path in self.inputs.items():
            if path is not None:
                argv.extend(["--" + key, str(path)])
        return cli.handle(self.parser.parse_args([*argv, *args]), [])

    def test_offsets_and_variable_sample_rates(self):
        self.evidence("harmony", values=(0, 0, 20, 40, 60, 80, 100, 120, 140, 160, 160), step=10, offset=250)
        result = self.run_compare("--curve", "0", "--duration-ms", "0", "--distance", "0")
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(len(result["pairs"]), 3)
        self.assertEqual(result["tracks"]["harmony"]["unit"], "vp")
        self.assertEqual(result["tracks"]["harmony"]["durationMs"], 80)

    def test_direction_duration_and_optional_distance(self):
        self.evidence("android", values=(0, 0, 20, 40, 60, 80, 80))
        self.assertEqual(self.run_compare()["outcome"], "passed")
        self.assertIn("distance", self.run_compare("--distance", "20")["pairs"][0]["reasons"])
        self.evidence("android", values=(0, 0, -40, -80, -120, -160, -160), step=60)
        self.assertEqual(set(self.run_compare()["pairs"][0]["reasons"]), {"curve", "direction", "duration"})

    def test_missing_track_is_never_a_pass_and_known_failure_is_preserved(self):
        self.inputs["harmony"] = None
        self.assertEqual(self.run_compare()["outcome"], "inconclusive")
        self.evidence("ios", values=(0, 0, -15, 60, 110, 160, 160))
        result = self.run_compare()
        self.assertEqual(result["outcome"], "failed")
        self.assertAlmostEqual(result["pairs"][0]["maxCurveDelta"], 55 / 160)
        self.assertEqual(result["pairs"][0]["atProgress"], 0.25)

    def test_stationary_missing_samples_early_stop_and_stale_goal(self):
        for setting in (
            {"step": 150},
            {"values": (0, 0, 0, 0, 0)},
            {"partial": True},
            {"reason": "background"},
            {"values": (0, 0, 40, 80, 120, 160)},
            {"truncated": True},
        ):
            self.evidence("harmony", **setting)
            self.assertEqual(self.run_compare()["outcome"], "inconclusive")
        self.evidence("harmony")
        path = self.inputs["harmony"]
        raw = json.loads(path.read_text())
        for field, value in (("missed", 1), ("value", None)):
            rows = raw["samples"]
            original = rows[3][field]
            rows[3][field] = value
            write_json(path, raw)
            self.assertEqual(self.run_compare()["outcome"], "inconclusive")
            rows[3][field] = original
        rows[-1]["goal"]["y"] += 5
        write_json(path, raw)
        self.assertEqual(self.run_compare()["outcome"], "inconclusive")

    def test_only_genuine_unchanged_ios_holds_are_accepted(self):
        for key in self.inputs:
            f = self.inputs[key]
            original = f.read_bytes()
            raw = json.loads(original)
            raw["samples"][3]["held"] = True
            write_json(f, raw)
            self.raises("INVALID_ARGUMENT", self.run_compare)
            f.write_bytes(original)

    def test_collapsed_normalized_intervals_never_divide_by_zero(self):
        self.evidence("harmony", values=(0, 0, 20, 90, 100, 100))
        path = self.inputs["harmony"]
        raw = json.loads(path.read_bytes())
        for row, t in zip(raw["samples"], [0, 7.105427357601002e-15, 30, 80, 80.00000000000001, 99]):
            row["t"] = t
        write_json(path, raw)
        self.assertEqual(self.run_compare()["outcome"], "inconclusive")

    def test_html_report_escapes_names_and_refuses_overwrite(self):
        self.evidence("android", node="</script><script>alert(1)</script>")
        html = self.root / "motion.html"
        self.run_compare("--html", str(html))
        self.assertNotIn("__MOTION_JSON__", html.read_text())
        self.assertNotIn("<script>alert(1)", html.read_text())
        self.raises("OUTPUT_EXISTS", self.run_compare, "--html", str(html))

    def test_rejects_wrong_platform_unit_tolerance_and_argument_types(self):
        for key, value in (("unit", "dp"), ("format", "old"), ("platform", "android"), ("recordingId", "bad")):
            self.evidence("ios")
            track = json.loads(self.inputs["ios"].read_text())
            track[key] = value
            write_json(self.inputs["ios"], track)
            self.raises("INVALID_ARGUMENT", self.run_compare)
        self.evidence("ios")
        for opt in ("--curve", "--max-gap-ms", "--duration-ms"):
            self.raises("INVALID_ARGUMENT", self.run_compare, opt, "nan")

    def test_real_export_roundtrip_and_no_overwrite(self):
        store = animation.Recordings(self.root / "android-store", "android")
        rec = store.save(data(recording()), KEY, [NAME])
        out = self.root / "out.json"
        args = self.parser.parse_args(
            ["motion-export", "android", "--node", NAME, "--recording-id", KEY, "--out", str(out)]
        )
        with patch.object(motion_compare, "_recording", return_value=rec):
            result = motion_compare.export(args)
            self.assertEqual(result["samples"], 7)
            self.raises("OUTPUT_EXISTS", motion_compare.export, args)
        parsed = motion_compare._read(out, "android")
        self.assertEqual(parsed["samples"][2]["value"]["y"], -10)
