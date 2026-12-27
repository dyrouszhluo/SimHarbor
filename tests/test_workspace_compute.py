import json
import shutil
import subprocess
import sys
import tempfile
import time
from argparse import Namespace
from unittest.mock import Mock, patch

from simharbor import (
    assignment,
    containers,
    devices,
    workspace_compute,
    workspace_native,
    workspace_save,
    workspace_store,
)
from simharbor.errors import Failure
from simharbor.workspace import fingerprint
from tests.base import Case, task


class ComputeTests(Case):
    def setUp(self):
        super().setUp()
        src = self.root / "fixture"
        shutil.copytree(self.work, src)
        self.rev = workspace_store.initialize("compute", src)["revision"]
        self.branch = workspace_store.Workspace("compute")

    def test_explicit_size_and_no_host_mounts(self):
        with patch.object(containers, "build"):
            for size, cpu in (("small", 1), ("medium", 2)):
                name, cmd = containers.command(workspace_size=size)
                self.assertIn(name, cmd)
                self.assertIn(f"--cpus={cpu}", cmd)
                self.assertIn("--network=none", cmd)
                self.assertIn("--read-only", cmd)
                self.assertIn("--cap-drop=ALL", cmd)
                self.assertNotIn("--volume", cmd)
                self.assertNotIn("--mount", cmd)
                self.assertNotIn("--publish", cmd)
                self.assertEqual(cmd[-1], "workspace")
            self.raises("INVALID_ARGUMENT", containers.command, workspace_size="large")
            self.raises("INVALID_ARGUMENT", containers.command, workspace_size="small", port=7491)

    def guest(self, script):
        target = self.root / "scratch"
        target.mkdir()
        code = "from simharbor import workspace_guest as wg; wg.ROOT=wg.Path(" + repr(str(target)) + "); wg.run()"
        with tempfile.TemporaryFile() as stdin:
            workspace_compute.pack(stdin, self.branch, self.rev, [sys.executable, "-c", script], ["result"], 5)
            with subprocess.Popen(
                [sys.executable, "-B", "-c", code], stdin=stdin, stdout=subprocess.PIPE, bufsize=0
            ) as guest:
                return workspace_compute.receive(guest, 6, time.monotonic(), ["result"])

    def test_untrusted_results_are_bounded_and_only_named_bytes_are_captured(self):
        data, outputs, _ = self.guest(
            'from pathlib import Path;print("line"*9000);Path("private").write_text("secret");'
            'Path("result").write_bytes(Path("Sources/App.swift").read_bytes())'
        )
        self.assertEqual(data["phase"], "completed")
        self.assertTrue(data["truncated"])
        self.assertEqual(outputs, {"result": b"var saved = false\r\n"})

    def test_output_symlink_rejected(self):
        data, outputs, _ = self.guest('from pathlib import Path;Path("result").symlink_to("Sources/App.swift")')
        self.assertEqual(data["error"], "OUTPUT_UNAVAILABLE")
        self.assertFalse(outputs)

    def test_no_publish_on_nonzero_exit(self):
        data, outputs, _ = self.guest('open("result","w").write("partial");raise SystemExit(7)')
        self.assertEqual(data["exitCode"], 7)
        self.assertEqual(data["phase"], "failed")
        self.assertFalse(outputs)

    def test_bad_artifact_or_compute_request_never_starts_docker(self):
        args = Namespace(
            workspace_action="exec", name="compute", at=None, size="small", output=["../escape"], timeout=30
        )
        with patch.object(containers, "command") as cmd:
            self.raises("INVALID_ARGUMENT", workspace_compute.execute, args, ["cmd"])
            self.raises("INVALID_ARGUMENT", workspace_compute.execute, args, [])
        cmd.assert_not_called()
        self.assertFalse(self.branch.runs()["runs"])

    def test_cold_hello_waits_only_for_the_first_fresh_snapshot(self):
        snapshot = {
            "state": "connected",
            "connected": True,
            "freshness": "fresh",
            "seq": 1,
            "snapshot": {"storage": {"count": 1}, "route": "main", "logs": ["do not retain"]},
        }
        read = Mock(side_effect=[{"state": "waiting"}, snapshot])
        report, artifacts = {}, {}
        with patch.object(workspace_native.time, "sleep"):
            workspace_native.observe(report, artifacts, read)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(json.loads(artifacts["touchrig.json"]), {"route": "main", "storage": {"count": 1}})
        self.assertEqual(report["touchrig"]["fields"], ["count"])
        for state in (
            {"state": "waiting"},
            {"state": "paused"},
            {**snapshot, "gap": True},
            {"state": "disconnected"},
        ):
            self.raises("STREAM_UNAVAILABLE", workspace_native.observe, {}, {}, lambda s=state: s, timeout=0)

    def test_only_an_explicit_current_state_reader_can_confirm_a_snapshot_after_a_gap(self):
        instance = "a" * 32
        live = {
            "processInstance": instance,
            "state": "connected",
            "connected": True,
            "freshness": "fresh",
            "seq": 65,
        }
        snapshot = dict(live, gap=True, snapshot={"storage": {"exports": 1}})
        page = dict(live, gap=False, events=[], nextCursor=65)
        changes = Mock(return_value=page)
        report, artifacts = {}, {}
        workspace_native.observe(report, artifacts, lambda: snapshot, changes=changes)
        changes.assert_called_once_with({"processInstance": instance, "after": 65, "timeoutMs": 0})
        self.assertTrue(report["touchrig"]["resynced"])
        self.assertEqual(report["touchrig"]["seq"], 65)
        self.assertNotIn(instance, json.dumps(report))
        self.assertEqual(json.loads(artifacts["touchrig.json"])["storage"], {"exports": 1})
        for mutation in (
            {"processInstance": "b" * 32},
            {"connected": False},
            {"state": "paused"},
            {"freshness": "stale"},
            {"gap": True},
            {"seq": 66},
            {"nextCursor": 66},
            {"events": [{"seq": 66}]},
        ):
            with self.subTest(mutation=mutation):
                changes.return_value = {**page, **mutation}
                outputs = {}
                self.raises(
                    "STREAM_UNAVAILABLE",
                    workspace_native.observe,
                    {},
                    outputs,
                    lambda: snapshot,
                    timeout=0,
                    changes=changes,
                )
                self.assertFalse(outputs)

        changes.reset_mock()
        for broken in (
            {"state": "paused"},
            {"connected": False},
            {"freshness": "stale"},
            {"snapshot": None},
            {"processInstance": None},
            {"seq": 0},
        ):
            self.raises(
                "STREAM_UNAVAILABLE",
                workspace_native.observe,
                {},
                {},
                lambda b=broken: {**snapshot, **b},
                timeout=0,
                changes=changes,
            )
        changes.assert_not_called()

    def retained(self):
        key, rev = self.branch.begin("ios")
        self.branch.finish(key, {"phase": "completed", "released": False}, {})
        self.state["id"] = key
        self.state["label"] = f"SimHarbor-alpha-{key[:12]}"
        self.state["config"]["workspaceRef"] = {"name": "compute", "revision": rev, "runId": key}
        devices.save(self.state)
        assignment.assign(self.state, task())
        record = assignment.read_task(self.state)
        record["phase"] = "failed"
        assignment.persist(self.state, record)
        path = "Sources/App.swift"
        assignment.patch(
            self.state, record, path, assignment.source(self.state, record, path)[2], "false", "true"
        )
        record["phase"] = "verified"
        record["attempts"] = [
            {
                "sequence": 1,
                "status": "verified",
                "source": fingerprint(self.work),
                "checks": [{"scenario": "launch", "round": 1, "assertions": 1}],
            }
        ]
        assignment.persist(self.state, record)
        return record

    def test_verified_agent_save_is_one_transaction_and_no_device_is_required(self):
        record = self.retained()
        with patch("simharbor.devices.verify", side_effect=AssertionError):
            published = workspace_save.publish(self.branch, "alpha")
        self.assertEqual(published["taskDigest"], record["digest"])
        self.assertEqual(published["phase"], "verified")
        self.assertEqual(published["revision"], self.branch.status()["revision"])
        self.assertEqual(self.branch.read("Sources/App.swift")["text"], "var saved = true\r\n")
        self.assertIn("acceptance.json", published["artifacts"])
        self.assertEqual(self.branch.runs()["runs"][0]["phase"], "verified")

    def test_old_retained_box_cannot_overwrite_current_state(self):
        self.retained()
        self.branch.commit(self.rev, {"note.md": "new plan"})
        self.raises("STALE_WORKSPACE", workspace_save.publish, self.branch, "alpha")
        workspace_save.publish(self.branch, "alpha", "proposal")
        self.assertIn("true", workspace_store.Workspace("proposal").read("Sources/App.swift")["text"])
        self.assertIn("false", self.branch.read("Sources/App.swift")["text"])
        self.assertEqual(self.branch.read("note.md")["text"], "new plan")

    def test_unverified_edits_or_changed_tests_cannot_be_committed(self):
        self.retained()
        (self.work / "Sources/App.swift").write_text("different edit")
        self.raises("NOT_VERIFIED", workspace_save.publish, self.branch, "alpha")
        (self.work / "Settings.json").write_text('{"change":1}')
        self.raises("FIXED_INPUTS_CHANGED", workspace_save.publish, self.branch, "alpha")
        self.assertEqual(self.branch.status()["revision"], self.rev)

    def test_failed_attempt_stays_visible(self):
        args = Namespace(workspace_action="exec", name="compute", at=None, size="small", output=[], timeout=30)
        with patch.object(
            workspace_compute, "docker", side_effect=Failure("IMAGE_BUILD_FAILED", "private failure", 3)
        ):
            self.raises("IMAGE_BUILD_FAILED", workspace_compute.execute, args, ["cmd"])
        run = self.branch.runs()["runs"][0]
        self.assertEqual(run["phase"], "blocked")
        self.assertEqual(self.branch.result(run["runId"])["error"], "IMAGE_BUILD_FAILED")
        self.assertNotIn("private failure", str(self.branch.result(run["runId"])))
