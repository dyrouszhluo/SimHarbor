import json
import subprocess
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/stress-watch"


class StressWatchTests(unittest.TestCase):
    def test_short_run_covers_two_checkpoint_boundaries_and_all_platforms(self):
        result = subprocess.run(
            [sys.executable, "-B", SCRIPT, "--samples", "61"], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["ok"])
        rows = {(r["platform"], r["scene"]): r for r in report["results"]}
        self.assertEqual(len(rows), 12)
        for platform in ("android", "harmony", "ios"):
            static = rows[platform, "static"]
            self.assertEqual(static["changedFrames"], 1)
            self.assertLess(static["v2Bytes"], static["fullBytes"])
            self.assertEqual(rows[platform, "sparse"]["changedFrames"], 9)
            self.assertGreater(rows[platform, "churn"]["removals"], 0)
            self.assertEqual(rows[platform, "dense"]["changedFrames"], 61)
        self.assertTrue(all(r["maxDeltas"] == 29 and r["seeks"] >= 24 for r in rows.values()))
        limits = report["iosBudget"]
        self.assertTrue(limits["rejectedExtraNode"])
        counts = limits["projectedSamplesWithinBudget"]
        self.assertLess(counts["dense"], counts["static"])
        self.assertLess(counts["static"], 2000)
