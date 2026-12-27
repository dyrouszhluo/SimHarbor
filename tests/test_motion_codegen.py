import json
import math
import re
import unittest

from simharbor.errors import Failure
from simharbor.motion_codegen import sources

PLAYBACK = {"format": "simharbor-playback/v1", "durationMs": 300.01, "progress": [0, -0.25, 1.125, 1]}


class MotionCodegenTests(unittest.TestCase):
    def test_fixed_api_and_common_numeric_table(self):
        for duration, points in (
            (50, [0, 1]),
            (300.01, PLAYBACK["progress"]),
            (5000, [0, -1, 2, 1e-9, math.pi / 3] + [0.25] * 595 + [1]),
        ):
            files = sources({**PLAYBACK, "durationMs": duration, "progress": points})
            self.assertEqual(set(files), {"SimHarborMotion." + ext for ext in ("swift", "kt", "ts")})
            for file, text in files.items():
                with self.subTest(file=file, duration=duration):
                    self.assertIn("SimHarborMotion", text)
                    self.assertIn("progress(", text)
                    self.assertIn("value(", text)
                    self.assertIn(" = " + repr(float(duration)), text)
                    table = re.search(r"samples[^=]*= (?:doubleArrayOf\(|\[)([0-9.eE+\s,-]+)", text)
                    self.assertIsNotNone(table)
                    self.assertEqual(json.loads("[" + table.group(1) + "]"), points)

    def test_rejects_unknown_fields_and_non_numeric_input(self):
        bad = [None, [], {}, {**PLAYBACK, "name": "user-controlled"}, {**PLAYBACK, "format": "v2"}]
        bad.extend({k: v for k, v in PLAYBACK.items() if k != field} for field in PLAYBACK)
        for value in (True, False, None, math.nan, math.inf, -math.inf, 10**500, "0); evil()", {}, []):
            bad.append({**PLAYBACK, "durationMs": value})
            bad.append({**PLAYBACK, "progress": [0, value, 1]})
        for duration in (49.999, 5000.001, "300"):
            bad.append({**PLAYBACK, "durationMs": duration})
        for points in (None, "01", (0, 1), [], [0], [0] * 601 + [1], [1, 0], [0, -1.01, 1], [0, 2.01, 1]):
            bad.append({**PLAYBACK, "progress": points})
        for data in bad:
            with self.subTest(data=data):
                with self.assertRaises(Failure) as error:
                    sources(data)
                self.assertEqual(error.exception.code, "INVALID_ARGUMENT")
