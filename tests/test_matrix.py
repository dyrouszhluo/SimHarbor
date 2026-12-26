import json
import shutil
import sys
import threading
import uuid
from pathlib import Path
from unittest.mock import patch

from simharbor import devices, host, learning, matrix, session
from simharbor.common import mkdir, write_json
from simharbor.errors import Failure
from simharbor.workspace import fingerprint, workspace
from tests.base import Case


def copy_tree(source, destination, config):
    return Path(shutil.copytree(source, destination))


class MatrixTests(Case):
    """Exercise actual task storage, JSONL, evidence, cleanup and scoring with a portable device double."""

    def mock(self, name, **options):
        hook = patch("simharbor." + name, **options)
        self.addCleanup(hook.stop)
        return hook.start()

    def setUp(self):
        super().setUp()
        self.source = self.root / "original"
        self.input = mkdir(self.source / "Sources") / "App.swift"
        self.input.write_text("                Button(action: counter.increment) {\n")
        self.spec = json.loads((host.ROOT / "templates/Counter/feature.json").read_text())
        models = [{"name": item, "id": item} for item in ("iPhone A", "iPad B")]
        self.catalog = self.mock(
            "devices.catalog", return_value=[{"id": "ios", "version": "19.0", "models": models}]
        )
        self.sim = self.mock("devices.sim", side_effect=lambda *a, **kw: str(uuid.uuid4()))
        self.mock(
            "devices.verify",
            side_effect=lambda state, allow_missing=False: "Missing" if allow_missing else "Booted",
        )
        self.mock("devices.boot")
        self.mock("devices.shutdown")
        self.mock("session.idle")
        self.mock("worker.rpc")
        self.mock("runtime.launch")
        self.mock("matrix.copy_source", side_effect=copy_tree)
        self.mock("session.copy_source", side_effect=copy_tree)
        self.mock(
            "session.run_app",
            side_effect=lambda state: {"build": {"id": "build", "source": fingerprint(workspace(state))}},
        )
        self.flow = self.mock("flows.run_flow", side_effect=self.scenario)
        self.options = {"command": [sys.executable, "-m", "examples.add_feature", "--jsonl"]}
        self.already_passes = False
        self.barrier = None

    def scenario(self, state, steps, folder):
        if self.barrier and folder.name.startswith("1-") and folder.parent.name == "1":
            self.barrier.wait(12)
        mkdir(folder)
        image = folder / "screen.png"
        image.write_bytes(b"fixture")
        report = {"assertions": 5, "artifacts": {"screenshot": str(image)}, "report": str(folder / "report.json")}
        write_json(folder / "report.json", report)
        if not self.already_passes and not (workspace(state) / "Sources/SubtractButton.swift").exists():
            raise Failure(
                "ASSERTION_FAILED",
                "missing button",
                1,
                report={
                    **report,
                    "failure": {"index": 1, "op": "ui.wait", "error": {"expected": {"target": "count.subtract"}}},
                },
            )
        return report

    def run_matrix(self, models=("iPhone A",), jobs=1, options=None):
        return matrix.matrix(
            self.state["config"], self.spec, models, None, jobs, "fixture", False, options=options
        )

    def test_parallel_coding_copies_and_archives_each_result(self):
        self.barrier = threading.Barrier(2)
        original = self.input.read_bytes()
        report = self.run_matrix(("iPhone A", "iPad B"), 2, self.options)
        self.assertTrue(report["passed"], report)
        self.assertTrue(report["sameSolution"])
        self.assertEqual(self.input.read_bytes(), original)
        self.assertEqual(report, json.loads(Path(report["report"]).read_text()))
        self.assertEqual([r["device"] for r in report["results"]], ["iPhone A", "iPad B"])
        self.assertEqual(len({r["instance"] for r in report["results"]}), 2)
        aggregate = learning.summarize()[0]
        self.assertEqual(aggregate["driverSteps"], 8)
        self.assertEqual(aggregate["sourceReads"], 2)
        self.assertEqual(aggregate["sourceBytes"], 2 * len(original))
        cohorts = learning.summarize(cohorts=True)
        self.assertEqual({r["cohort"]["device"] for r in cohorts}, {"iPhone A", "iPad B"})
        for row in cohorts:
            self.assertEqual(row["cohort"]["source"], report["source"])
            self.assertEqual(row["fixed"], 1)
            self.assertFalse(row["cohort"]["recall"])
            self.assertEqual(row["sourceReads"], 1)
        for result in report["results"]:
            self.assertTrue(result["removed"])
            self.assertFalse(devices.path_for(result["name"]).exists())
            self.assertEqual(result["attempts"], 2)
            self.assertEqual(result["driver"]["steps"], 4)
            self.assertTrue(Path(result["driver"]["trace"]).is_file())
            self.assertTrue(Path(result["last"]["patch"]).is_file())
            root = Path(result["evidence"])
            self.assertFalse((root / "original.json").exists())
            self.assertFalse((root / "task.json").exists())
            before = json.loads((root / "1/attempt.json").read_text())
            self.assertTrue(Path(before["failure"]["artifacts"]["screenshot"]).is_file())
            for check in result["last"]["checks"]:
                moved = json.loads(Path(check["report"]).read_text())
                self.assertEqual(moved["artifacts"]["screenshot"], check["screenshot"])
                self.assertTrue(Path(check["screenshot"]).is_file())

    def test_stop_after_create_preserves_only_an_unverified_patch(self):
        report = self.run_matrix(options={**self.options, "steps": 2})
        row = report["results"][0]
        self.assertFalse(report["passed"])
        self.assertIsNone(report["sameSolution"])
        self.assertTrue(row["removed"])
        self.assertEqual(row["phase"], "edited")
        self.assertIn("SubtractButton", Path(row["unverifiedPatch"]).read_text())
        self.assertNotIn("patch", row["last"])

    def test_healthy_and_blocked_baselines_do_not_call_driver(self):
        self.already_passes = True
        with patch("simharbor.driver.loop") as loop:
            self.assertTrue(self.run_matrix(options=self.options)["passed"])
            self.flow.side_effect = Failure("BUSY", "another writer", 3)
            row = self.run_matrix(options=self.options)["results"][0]
            self.assertEqual(row["status"], "blocked")
            self.assertTrue(row["removed"])
            loop.assert_not_called()

    def test_driver_error_keeps_baseline_and_reports_blocked(self):
        row = self.run_matrix(options={"command": [sys.executable, "-c", "pass"]})["results"][0]
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(row["error"]["code"], "DRIVER_EXITED")
        self.assertTrue(Path(row["last"]["evidence"]).is_file())
        self.assertTrue(row["removed"])

    def test_multiple_jobs_use_snapshot_even_if_original_changes(self):
        def change_source(*args, **kwargs):
            self.input.write_text("changed during the first case\n")
            return self.scenario(*args, **kwargs)

        self.already_passes = True
        self.flow.side_effect = change_source
        report = self.run_matrix(("iPhone A", "iPhone A"))
        self.assertTrue(report["passed"])
        self.assertTrue(report["sameInputs"])
        self.assertNotEqual(report["source"], fingerprint(self.source))

    def test_archive_failure_stops_and_retains_source_copy(self):
        with patch("simharbor.matrix.archive", side_effect=OSError("disk full")):
            row = self.run_matrix()["results"][0]
        self.assertEqual(row["archiveError"]["code"], "IO_ERROR")
        self.assertFalse(row["removed"])
        self.assertTrue((devices.path_for(row["name"]) / "state.json").is_file())

    def test_preflight_rejects_invalid_profiles_and_driver_configuration(self):
        self.raises("PROFILE_MISSING", self.run_matrix, ["iPhone A", "Other"])
        self.raises("INVALID_ARGUMENT", self.run_matrix, jobs=5)
        self.raises(
            "INVALID_ARGUMENT", self.run_matrix, options={"command": [], "docker": True, "image": "--invalid"}
        )
        self.raises("INVALID_ARGUMENT", self.run_matrix, options={**self.options, "steps": 0})
        self.sim.assert_not_called()

    def test_cleanup_cannot_remove_a_replacement_with_the_same_name(self):
        self.raises("INSTANCE_CHANGED", session.manage, "alpha", "rm", True, identity=uuid.uuid4().hex)
        self.assertTrue(self.work.is_dir())
