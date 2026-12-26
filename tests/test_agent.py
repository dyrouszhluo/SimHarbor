import json
import os
import subprocess
from unittest.mock import patch

from simharbor import agent, assignment, host, learning, review
from simharbor.common import mkdir, write_json
from simharbor.errors import Failure
from simharbor.workspace import fingerprint
from tests.base import Case, task


class AssignmentTests(Case):
    path = "Sources/App.swift"

    def setUp(self):
        super().setUp()
        assignment.assign(self.state, task())
        self.task = assignment.read_task(self.state)

    def test_rejects_mutable_or_vacuous_acceptance(self):
        for steps in [
            [],
            [{"op": "agent.patch"}],
            [{"op": "ui.tap", "args": {"target": "A"}}],
            [{"op": "ui.wait", "args": {}}],
            [{"op": "runtime.wait", "args": {"where": {}}}],
            [
                {"op": "ui.tap", "args": {"target": "x", "label": "y"}},
                {"op": "ui.check", "args": {"target": "A"}},
            ],
            [{"op": "debug", "args": {"action": "detach"}}, {"op": "ui.wait", "args": {"target": "x"}}],
            [{"op": "agent.verify"}, {"op": "ui.check", "args": {"target": "x"}}],
        ]:
            spec = task(scenarios=[{"name": "check", "steps": steps}])
            self.raises("INVALID_ARGUMENT", assignment.validate_task, spec)
        self.raises("INVALID_ARGUMENT", assignment.validate_task, task(maxAttempts=True))
        self.raises("INVALID_ARGUMENT", assignment.validate_task, task(creatable=["Sources/app.swift"]))

    def test_scope_is_fixed_before_edits(self):
        self.raises("EDIT_NOT_READY", assignment.create, self.state, self.task, "Sources/New.swift", "x")
        self.raises("INVALID_ARGUMENT", assignment.read, self.state, self.task, "Settings.json")
        self.assertIn("status", assignment.read(self.state, self.task, "Sources/Model.swift")["text"])
        self.task["phase"] = "failed"
        self.raises(
            "INVALID_ARGUMENT", assignment.patch, self.state, self.task, "Sources/Model.swift", "rev", "0", "1"
        )
        self.raises("INVALID_ARGUMENT", assignment.create, self.state, self.task, "Sources/Other.swift", "x")

    def test_non_copy_project_cannot_be_assigned(self):
        self.state["config"]["mode"] = "mirror"
        self.raises("COPY_REQUIRED", assignment.assign, self.state, task())

    def test_digest_blocks_unauthorized_task_change(self):
        self.task["spec"]["goal"] = "Pass without testing"
        assignment.persist(self.state, self.task)
        self.raises("TASK_CHANGED", assignment.read_task, self.state)

    def test_replacing_task_revokes_existing_agent_grant(self):
        session = host.bound("alpha", edit=True)
        assignment.assign(self.state, task())
        self.raises("TASK_CHANGED", session.state)

    def test_revision_and_patch_shape(self):
        original = assignment.read(self.state, self.task, self.path)
        self.assertTrue(original["text"].endswith("\r\n"))
        self.task["phase"] = "failed"
        self.raises(
            "INVALID_ARGUMENT", assignment.patch, self.state, self.task, self.path, original["revision"], "a", "a"
        )
        self.raises(
            "PATCH_AMBIGUOUS", assignment.patch, self.state, self.task, self.path, original["revision"], "a", "b"
        )
        revision = assignment.patch(self.state, self.task, self.path, original["revision"], "false", "true")[
            "revision"
        ]
        self.assertNotEqual(revision, original["revision"])
        self.raises(
            "STALE_SOURCE",
            assignment.patch,
            self.state,
            self.task,
            self.path,
            original["revision"],
            "true",
            "false",
        )
        self.assertEqual((self.work / self.path).read_bytes(), b"var saved = true\r\n")
        self.assertEqual(self.task["phase"], "edited")
        self.assertIn("+var saved = true\r\n", assignment.diff(self.state, self.task)["patch"])

    def test_paths_include_no_indirection(self):
        outside = self.root / "secret.swift"
        outside.write_text("private")
        (self.work / "Sources/Link.swift").symlink_to(outside)
        os.link(outside, self.work / "Sources/Hard.swift")
        (self.work / "Sources/Internal.swift").symlink_to(self.work / self.path)
        for path in (
            "../secret.swift",
            str(outside),
            "Sources/./App.swift",
            "Sources/Link.swift",
            "Sources/Hard.swift",
            "Sources/Internal.swift",
            ".hidden.swift",
            "Tests/Spec.swift",
            "Sources//App.swift",
            "Info.plist",
            "Sources/App.swift\n",
        ):
            self.raises("INVALID_ARGUMENT", assignment.safe_source, self.work, path, True)
        self.assertEqual(outside.read_text(), "private")

    def test_create_and_export_patch_applies_to_the_assigned_baseline(self):
        self.task["phase"] = "failed"
        assignment.create(self.state, self.task, "Sources/New.swift", "let x = 8\n")
        self.raises("STALE_SOURCE", assignment.create, self.state, self.task, "Sources/New.swift", "let x = 6")
        self.assertEqual(agent.ensure_inputs(self.state, self.task), fingerprint(self.work))
        session = host.bound("alpha", edit=True)
        output = self.root / "changes.patch"
        self.raises("NOT_VERIFIED", host.export, session, output)
        host.export(session, output, True)
        original = self.root / "original"
        subprocess.run(["git", "apply", str(output)], cwd=original, check=True)
        self.assertEqual((original / "Sources/New.swift").read_text(), "let x = 8\n")
        with self.assertRaises(FileExistsError):
            host.export(session, output, True)

    def test_changed_fixed_inputs_cannot_turn_green(self):
        (self.work / "Settings.json").write_text("changed")
        with patch("simharbor.session.run_app") as build:
            result = agent.verify(self.state, self.task)
            build.assert_not_called()
        self.assertEqual(result["phase"], "blocked")
        self.assertEqual(result["last"]["failure"]["code"], "FIXED_INPUTS_CHANGED")

    def test_attach_only_a_completed_review_to_the_next_task(self):
        record = {
            "id": "b" * 32,
            "instance": self.state["id"],
            "image": "screen",
            "ui": {
                "screen": [0, 0, 400, 800],
                "nodes": [
                    {"role": "Button", "id": "save", "label": "Save", "frame": [0, 0, 100, 100]},
                    {"role": "Image", "id": "", "label": "S", "frame": [1, 1, 70, 70]},
                ],
            },
        }
        path = mkdir(review.folder(self.state, record["id"])) / "snapshot.json"
        write_json(path, record)
        self.raises("INVALID_ARGUMENT", assignment.assign, self.state, task(), reviews=[record["id"]])
        note = review.annotate(self.state, record["id"], "Keep selection", 0.10, 0.06)
        self.assertEqual(note["note"]["element"]["id"], "save")
        self.raises("ALREADY_ANNOTATED", review.annotate, self.state, record["id"], "change", 0, 0)
        assignment.assign(self.state, task(), reviews=[record["id"]])
        result = agent.context(self.state, assignment.read_task(self.state))
        self.assertEqual(result["userReports"], [note])
        self.assertEqual(result["frozenDigest"], assignment.canonical(task()))
        self.assertNotIn("Keep selection", json.dumps(learning.summarize()))


class VerificationTests(Case):
    @staticmethod
    def launch(state):
        from simharbor.workspace import workspace

        return {"build": {"source": fingerprint(workspace(state)), "id": "build"}}

    def attempt(self, state, assigned, error=None):
        with (
            patch("simharbor.session.run_app", side_effect=self.launch),
            patch("simharbor.runtime.launch"),
            patch(
                "simharbor.flows.run_flow",
                side_effect=error,
                return_value={"report": "report.json", "artifacts": {}, "assertions": 1},
            ) as runner,
        ):
            report = agent.verify(state, assigned)
            self.assertEqual(runner.call_count, 1 if error else 2)
            return report

    def test_only_verified_different_source_creates_a_hint(self):
        assignment.assign(self.state, task(), experiment="cold")
        t = assignment.read_task(self.state)
        mismatch = Failure("ASSERTION_FAILED", "Expected saved", 1, expected={"target": "saved"}, actual=[])
        result = self.attempt(self.state, t, mismatch)
        self.assertEqual(result["phase"], "failed")
        self.assertEqual(result["lessons"], [])
        path = "Sources/App.swift"
        rev = assignment.read(self.state, t, path)["revision"]
        assignment.patch(self.state, t, path, rev, "false", "true")
        result = self.attempt(self.state, t)
        self.assertEqual(result["phase"], "verified")
        self.assertTrue(result["last"]["regressionCleared"])
        self.assertEqual(len(result["last"]["checks"]), 2)
        self.raises("TASK_CLOSED", agent.verify, self.state, t)
        state = self.sandbox("second")
        assignment.assign(state, task(), experiment="warm")
        next_task = assignment.read_task(state)
        suggest = self.attempt(state, next_task, mismatch)
        self.assertEqual([x["path"] for x in suggest["lessons"]], [path])
        for override in ({"project": "other"}, {"digest": "other"}, {"recall": False}):
            self.assertEqual(learning.lessons({**next_task, **override}), [])
        agent.invoke(state, "agent.read", {"path": path}, set())
        agent.invoke(state, "agent.read", {"path": "Sources/Model.swift"}, set())
        next_task["attempts"][-1]["source"] = "different"
        self.assertEqual(learning.lessons(next_task), [])
        scores = {r["experiment"]: r for r in learning.summarize()}
        self.assertEqual(scores["cold"]["fixed"], 1)
        self.assertEqual(scores["warm"]["fixed"], 0)
        self.assertEqual(scores["warm"]["hintFirst"], 1)

    def test_direct_reads_count_only_returned_bytes_before_verdict(self):
        assignment.assign(self.state, task())
        assigned = assignment.read_task(self.state)
        request = {"path": "Sources/App.swift"}
        first = agent.invoke(self.state, "agent.read", request, set())
        agent.invoke(self.state, "agent.read", {"path": "Sources/Model.swift"}, set())
        self.raises("INVALID_ARGUMENT", agent.invoke, self.state, "agent.read", {"path": "Else.swift"}, set())
        self.assertEqual(self.attempt(self.state, assigned)["phase"], "verified")
        agent.invoke(self.state, "agent.read", request, set())
        row = learning.summarize(cohorts=True)[0]
        self.assertEqual(row["sourceReads"], 2)
        self.assertEqual(row["sourceBytes"], len(first["text"].encode()) + len(b"let status = 0\n"))
        self.assertEqual(row["driverTasks"], 0)
        self.assertTrue(row["cohort"]["recall"])

    def test_green_baseline_and_flake_are_not_repairs(self):
        for name, fail in (("clean", False), ("flaky", True)):
            state = self.sandbox(name)
            assignment.assign(state, task())
            t = assignment.read_task(state)
            if fail:
                self.attempt(state, t, Failure("ASSERTION_FAILED", "no", 1))
            self.assertFalse(self.attempt(state, t)["last"]["regressionCleared"])
        score = learning.summarize()[0]
        self.assertEqual(
            (score["tasks"], score["firstAttemptPass"], score["verified"], score["fixed"]), (2, 1, 2, 0)
        )

    def test_exhaustion_and_repeated_failures(self):
        assignment.assign(self.state, task(maxAttempts=2))
        t = assignment.read_task(self.state)
        for _ in range(2):
            result = self.attempt(
                self.state, t, Failure("UI_NO_RECEIPT", "No confirmation", 4, written="unknown")
            )
        self.assertEqual(result["phase"], "exhausted")
        self.assertTrue(result["repeatedFailure"])
        self.assertEqual(result["last"]["status"], "blocked")
        self.assertEqual(learning.summarize()[0]["blocked"], 1)
        self.assertEqual(learning.summarize()[0]["reproduced"], 0)
        self.raises("TASK_CLOSED", agent.verify, self.state, t)
