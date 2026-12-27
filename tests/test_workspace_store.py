import io
import json
import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from simharbor import assignment, mcp, workspace_mcp
from simharbor import workspace_store as store
from simharbor.common import home
from simharbor.errors import Failure
from simharbor.session import Session
from tests.base import Case, task


class WorkspaceTests(Case):
    def setUp(self):
        super().setUp()
        self.source = self.root / "import"
        self.source.mkdir()
        (self.source / "src").mkdir()
        self.code = self.source / "src/Color.swift"
        self.code.write_bytes(b"var color = 1\r\n")
        self.code.chmod(0o700)
        (self.source / "copy.swift").write_bytes(self.code.read_bytes())
        (self.source / "movie.mp4").write_bytes(b"\xff\xfe")
        for name in (".git", ".touchrig", ".tools", "node_modules", "build", "Pods", ".gradle", "dist"):
            folder = self.source / name
            folder.mkdir()
            (folder / "token").write_text("secret")
        for name in (
            ".env.staging",
            ".netrc",
            "key.p8",
            "local.properties",
            "cert.jks",
            "server.pem",
            "ignore.txt",
        ):
            (self.source / name).write_text("secret")
        self.base = store.initialize("demo", self.source, ["*.txt"])["revision"]
        self.branch = store.Workspace("demo")

    def test_import_deduplication_private_files_and_materialization(self):
        info = self.branch.status()
        self.assertEqual(info["files"], 3)
        self.assertLess(info["uniqueBytes"], info["bytes"])
        self.assertFalse(info["computeRequired"])
        self.assertEqual(self.branch.files()["files"], ["copy.swift", "movie.mp4", "src/Color.swift"])
        self.assertEqual(stat.S_IMODE((home() / "workspaces/state.sqlite").stat().st_mode), 0o600)
        self.raises("BINARY_FILE", self.branch.read, "movie.mp4")
        checkout = self.root / "materialized"
        self.branch.checkout(checkout)
        self.assertEqual((checkout / "movie.mp4").read_bytes(), b"\xff\xfe")
        self.assertTrue(os.access(checkout / "src/Color.swift", os.X_OK))
        self.raises("ALREADY_EXISTS", self.branch.checkout, checkout)
        self.assertFalse((checkout / ".tools").exists())

    def test_failure_after_publication_preserves_committed_run(self):
        with self.assertRaises(KeyboardInterrupt):
            with self.branch.running("docker") as (job, rev):
                self.branch.finish(job, {"phase": "completed"}, {"out.txt": b"correct"})
                raise KeyboardInterrupt
        result = self.branch.result(job)
        self.assertEqual(result["phase"], "completed")
        self.assertIn("out.txt", result["artifacts"])
        with self.assertRaisesRegex(ValueError, "earlier"):
            with self.branch.running("ios") as (failed, rev):
                raise ValueError("earlier")
        self.assertEqual(self.branch.result(failed)["phase"], "blocked")

    def test_no_host_shell_or_simulator_during_state_calls(self):
        with (
            patch("subprocess.Popen", side_effect=AssertionError),
            patch("simharbor.devices.verify", side_effect=AssertionError),
        ):
            rev = self.branch.edit(self.base, "src/Color.swift", "1", "2", "change one value")["revision"]
            self.assertEqual(self.branch.read("src/Color.swift", at=self.base)["text"], "var color = 1\r\n")
            self.assertEqual(self.branch.read("src/Color.swift")["text"], "var color = 2\r\n")
            self.branch.commit(rev, {"notes/plan.md": "next step"}, "resume after lunch")
            self.assertEqual(self.branch.history()["history"][0]["note"], "resume after lunch")
            self.assertEqual(self.branch.files(prefix="notes/")["files"], ["notes/plan.md"])
            self.assertEqual(self.code.read_bytes(), b"var color = 1\r\n")

    def test_old_state_cannot_modify_a_new_branch(self):
        self.assertEqual(self.branch.fork("exp", self.base)["copiedBytes"], 0)
        other = store.Workspace("exp")
        later = other.commit(self.base, {"plan.md": "parallel"})["revision"]
        new = self.branch.commit(self.base, {"plan.md": "primary"})["revision"]
        self.raises("REVISION_MISSING", self.branch.read, "plan.md", at=later)
        self.raises("STALE_WORKSPACE", self.branch.commit, self.base, {"plan.md": "wrong"})
        self.assertEqual(self.branch.read("plan.md")["revision"], new)
        self.assertEqual(other.read("plan.md")["text"], "parallel")
        self.raises("ALREADY_EXISTS", self.branch.fork, "exp")
        self.raises("PATCH_AMBIGUOUS", self.branch.edit, new, "plan.md", "absent", "bad")

    def test_transaction_rollback_symlink_and_case_alias(self):
        for path in (
            "../outside",
            "/tmp/test",
            "src//bad",
            "src/.env",
            "test.P8",
            "foo\\bar",
            "src",
            "Src/COLOR.SWIFT",
            "copy.swift/more",
        ):
            with self.subTest(path=path):
                self.raises("INVALID_ARGUMENT", self.branch.commit, self.base, {"first": "inside", path: "bad"})
        self.assertEqual(self.branch.status()["revision"], self.base)
        self.raises("FILE_MISSING", self.branch.read, "first")
        (self.source / "bad").symlink_to(self.code)
        self.raises("INVALID_ARGUMENT", store.initialize, "bad", self.source)
        self.raises("WORKSPACE_MISSING", store.Workspace("bad").status)
        with store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM objects").fetchone()[0], 2)

    def test_two_writers_get_one_new_head(self):
        gate = threading.Barrier(2)

        def apply(text):
            gate.wait(timeout=3)
            try:
                return self.branch.commit(self.base, {"note": text})["revision"]
            except Failure as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(apply, ("one", "two")))
        self.assertCountEqual(results, ["STALE_WORKSPACE", self.branch.status()["revision"]])
        self.assertEqual(len(self.branch.history()["history"]), 2)

    def test_compute_outputs_are_private_until_promoted_and_can_be_forked(self):
        job, old = self.branch.begin("docker")
        self.branch.commit(old, {"plan.md": "new"})
        report = self.branch.finish(
            job, {"phase": "completed"}, {"plan.md": b"old runtime", "report.txt": b"results"}
        )
        self.assertFalse(report["current"])
        self.assertNotIn("report.txt", self.branch.files()["files"])
        self.raises("STALE_WORKSPACE", self.branch.apply, job, old, ["plan.md"])
        self.raises("STALE_WORKSPACE", self.branch.apply, job, self.branch.status()["revision"], ["plan.md"])
        self.branch.fork("history", from_run=job)
        fork = store.Workspace("history")
        self.assertEqual(fork.read("plan.md")["text"], "old runtime")
        self.assertEqual(fork.read("report.txt")["text"], "results")
        self.assertEqual(self.branch.read("plan.md")["text"], "new")
        self.raises("RUN_MISSING", fork.result, job)
        self.raises("INVALID_ARGUMENT", self.branch.finish, job, {"phase": "completed"}, {})
        job, rev = self.branch.begin("docker")
        self.branch.finish(job, {"phase": "completed"}, {"report.txt": b"done"})
        self.raises("INVALID_ARGUMENT", self.branch.apply, job, rev, ["not-declared"])
        self.branch.apply(job, rev, ["report.txt"])
        self.assertEqual(self.branch.read("report.txt")["text"], "done")

    def test_mcp_never_receives_host_or_compute_capabilities(self):
        self.raises("INVALID_ARGUMENT", workspace_mcp.Session, "demo", [], [], False)
        limited = workspace_mcp.Session("demo", ["src/Color.swift"], [], False)
        self.assertEqual(set(limited.tools), {"workspace_read", "workspace_status", "workspace_diff"})
        self.raises("INVALID_ARGUMENT", limited.invoke, "workspace_read", {"path": "copy.swift"})
        editor = workspace_mcp.Session("demo", [], ["plan.md"], False)
        editor.invoke("workspace_write", {"path": "plan.md", "text": "hello", "base": self.base})
        self.raises(
            "STALE_WORKSPACE",
            editor.invoke,
            "workspace_write",
            {"path": "plan.md", "text": "bye", "base": self.base},
        )
        self.assertNotIn("workspace_evidence", editor.tools)
        self.assertNotIn("workspace_run", editor.tools)
        self.assertNotIn("workspace_exec", editor.tools)

    def test_multiple_files_and_plan_advance_as_one_revision_with_scoped_diffs(self):
        editor = workspace_mcp.Session("demo", [], ["src/Color.swift", "plan.md"], False)
        files = {"src/Color.swift": "var color = 6\n", "plan.md": "try the blue version"}
        change = {"changes": files, "base": self.base, "note": "mark both"}
        self.raises(
            "INVALID_ARGUMENT",
            editor.invoke,
            "workspace_commit",
            {**change, "changes": {**files, "secret.swift": "x"}},
        )
        self.raises("INVALID_ARGUMENT", editor.invoke, "workspace_commit", {**change, "changes": {}})
        self.assertEqual(self.branch.status()["revision"], self.base)
        published = editor.invoke("workspace_commit", change)["structuredContent"]
        self.assertEqual(self.branch.history()["history"][0]["note"], "mark both")
        self.assertEqual(len(self.branch.history()["history"]), 2)
        self.raises("STALE_WORKSPACE", editor.invoke, "workspace_commit", change)
        diff = editor.invoke("workspace_diff", {"path": "src/Color.swift"})["structuredContent"]
        self.assertEqual(diff["revision"], published["revision"])
        self.assertEqual(diff["base"], self.base)
        self.assertIn("+var color = 6", diff["patch"])
        self.assertNotIn("blue", str(diff))
        self.assertIn("/dev/null", self.branch.diff("plan.md")["patch"])
        self.assertFalse(self.branch.diff("plan.md", base=published["revision"])["changed"])
        self.raises("INVALID_ARGUMENT", editor.invoke, "workspace_diff", {"path": "copy.swift"})
        self.assertEqual(self.branch.diff("movie.mp4", at=self.base)["reason"], "BINARY_FILE")

    def test_only_authorized_native_evidence_can_be_read_offline(self):
        j, _ = self.branch.begin("ios")
        self.branch.finish(
            j, {"phase": "completed"}, {"touchrig.json": b'{"route":"home"}', "screen.png": b"screen"}
        )
        session = workspace_mcp.Session("demo", [], [], True)
        result = session.invoke("workspace_evidence", {"runId": j, "key": "touchrig.json"})
        self.assertEqual(result["structuredContent"]["touchrig"], {"route": "home"})
        self.branch.commit(self.base, {"new.md": "change"})
        self.assertFalse(
            session.invoke("workspace_evidence", {"runId": j, "key": "screen.png"})["structuredContent"][
                "current"
            ]
        )
        job, _ = self.branch.begin("docker")
        self.branch.finish(job, {"phase": "completed"}, {"screen.png": b"bad"})
        self.raises("INVALID_ARGUMENT", self.branch.evidence, job, "screen.png")
        output = io.StringIO()
        msg = {"id": 1, "jsonrpc": "2.0", "method": "tools/call", "params": {"name": "workspace_runs"}}
        mcp.serve(
            session,
            io.BytesIO((json.dumps(msg) + "\n").encode()),
            output,
            catalog=lambda s: s.tools,
            call=workspace_mcp.Session.invoke,
        )
        self.assertIn(j, output.getvalue())
        self.assertNotIn("touchrig.json", output.getvalue())

    def test_existing_frozen_agent_session_uses_state_only(self):
        assignment.assign(self.state, task())
        session = Session("alpha", pin_task=True)
        with (
            patch("simharbor.devices.verify", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
        ):
            self.assertEqual(session.call("agent.context")["phase"], "baseline")
            self.assertEqual(session.call("agent.files")["editable"], ["Sources/App.swift"])
            source = session.call("agent.read", {"path": "Sources/App.swift"})
            self.raises(
                "EDIT_NOT_READY",
                session.call,
                "agent.patch",
                {"path": "Sources/App.swift", "revision": source["revision"], "before": "false", "after": "true"},
            )
            self.assertEqual(session.call("agent.diff")["files"], [])
