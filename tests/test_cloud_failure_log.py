"""Local native failure details must never become job evidence."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from simharbor import cloud_runners, cloud_worker
from simharbor.errors import Failure


class FailureLogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.folder = self.root / "private"
        self.folder.mkdir(mode=0o700)
        env = patch.dict(os.environ, SIMHARBOR_FAILURE_DIR=str(self.folder))
        env.start()
        self.addCleanup(env.stop)
        self.client = Mock(profile={"token": "worker-key", "url": "http://private.invalid"})
        self.job = {
            "kind": "ios",
            "spec": {"kind": "ios", "steps": [{"op": "ui.wait", "args": {"label": "private-selector"}}]},
            "name": "demo",
            "revision": "a" * 32,
            "jobId": "b" * 32,
            "attempt": 2,
            "lease": "worker-lease",
        }
        self.log = self.folder / ("b" * 32 + "-2.json")

    def execute(self, error):
        with patch.object(cloud_runners, "run", side_effect=error):
            return cloud_worker._execute(self.client, self.job, Mock())

    def test_only_recognized_ark_debug_actions_in_receipt_and_local_log(self):
        self.job.update(kind="harmony", spec={"kind": "harmony", "package": "dev.demo.app"})
        failure = Failure("ARK_DEBUG_FAILED", "Release failed.", 3, stage="debug", debugAction="continue")
        report, _ = self.execute(failure)
        self.assertEqual(report["debugAction"], "continue")
        self.assertEqual(json.loads(self.log.read_bytes())["debugAction"], "continue")
        failure.details["debugAction"] = "private value"
        self.assertNotIn("debugAction", self.execute(failure)[0])

    def test_private_bounded_workflow_diagnostics_and_minimal_public_receipt(self):
        failure = Failure(
            "FLOW_FAILED",
            "Could not find title at /src/Editor.swift:17",
            1,
            stage="flow",
            report={"steps": [], "failure": {"index": 0}},
            detail="compiler hint\nworker-key worker-lease http://private.invalid\n"
            "--profile owner.json\nAuthorization: Bearer private-data\n" + "test " * 1200,
            profile="profile-body",
            args="service-args",
        )
        self.assertEqual(
            self.execute(failure),
            ({"phase": "failed", "error": "FLOW_FAILED", "stage": "flow", "failedStep": 1}, {}),
        )
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)
        raw = self.log.read_text()
        record = json.loads(raw)
        self.assertEqual(record["stage"], "flow")
        self.assertEqual(record["failedStep"], 1)
        self.assertEqual(record["code"], "FLOW_FAILED")
        self.assertIn("Editor.swift:17", record["message"])
        self.assertIn("compiler hint", record["detail"])
        self.assertEqual(len(record["detail"]), 4000)
        for secret in ("worker-key", "worker-lease", "private", "owner.json", "profile-body", "service-args"):
            self.assertNotIn(secret, raw)

    def test_match_build_hints_to_materialized_sources_without_exposing_text(self):
        failure = Failure(
            "COMMAND_FAILED",
            "error",
            stage="build",
            detail=(
                "/private/root/android/mobile/src/Main.java:82: error: do not expose this text\n"
                "mobile/src/Main.java:82: 错误: 未找到符号\n"
                "/tmp/foo/Build.java:22: missing\n"
                "/tmp/foo/Foo.kt:1: compiler error\n"
                "mobile/src/More.kt:33:11: error: unresolved\n"
                "/tmp/foo/Main.java:0: error\n"
            ),
        )
        paths = [
            "android/Main.java",
            "android/mobile/src/Main.java",
            "android/mobile/src/More.kt",
            "other/Foo.kt",
        ]
        out = cloud_worker._locations(failure, {"subdir": "android"}, {"paths": paths})
        self.assertEqual(out, [{"path": paths[1], "line": 82}, {"path": paths[2], "line": 33}])
        failure.details["stage"] = "debug"
        self.assertEqual(cloud_worker._locations(failure, {"subdir": "android"}, {"paths": paths}), [])

    def test_ios_diagnostics_fallback_and_dependency_stage(self):
        failure = Failure("BUILD_FAILED", "Build failed.", 1, stage="build", diagnostics=["error: no symbol"])
        self.execute(failure)
        self.assertEqual(json.loads(self.log.read_bytes())["detail"], "error: no symbol")
        self.job.update(kind="harmony", spec={"kind": "harmony", "package": "dev.demo.app"}, attempt=3)
        failure = Failure("TOOL_MISSING", "Missing ohpm", 3, stage="dependencies", detail="ohpm install")
        report, files = self.execute(failure)
        self.assertEqual(report, {"phase": "blocked", "error": "TOOL_MISSING", "stage": "dependencies"})
        self.assertEqual(files, {})
        second = self.folder / ("b" * 32 + "-3.json")
        self.assertEqual(json.loads(second.read_text())["detail"], "ohpm install")

    def test_rejects_unrecognized_metadata_and_ignores_log_paths(self):
        other = self.root / "arbitrary"
        other.write_text("unrelated file contents")
        failure = Failure(
            "invalid code",
            "x" * 1200,
            stage="untrusted",
            failedStep=-2,
            detail="Build error\n" + "a" * 43 + "\n" + '{"profile":"private"}',
            log=str(other),
        )
        self.execute(failure)
        record = json.loads(self.log.read_text())
        self.assertEqual(set(record), {"code", "message", "detail"})
        self.assertEqual(record["code"], "WORKER_ERROR")
        self.assertEqual(len(record["message"]), 512)
        self.assertEqual(record["detail"], "Build error\n[REDACTED]\n[REDACTED]")

    def test_no_opt_in_or_non_mobile_job_or_service_failure_writes_nothing(self):
        failure = Failure("COMMAND_FAILED", "Local only")
        with patch.dict(os.environ, SIMHARBOR_FAILURE_DIR=""):
            self.execute(failure)
        with self.assertRaises(Failure):
            self.execute(Failure("LEASE_LOST", "Service"))
        self.job.update(kind="inspect", spec={"kind": "inspect"})
        self.execute(failure)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_rejects_untrusted_directories_and_invalid_components(self):
        alias = self.root / "alias"
        alias.symlink_to(self.folder)
        parent = self.root / "parent"
        parent.symlink_to(self.root)
        failure = Failure("FAIL", "Failed")
        for path in ("relative", self.root / "missing", alias, parent / "private", self.root / "../private"):
            with self.subTest(path=path), patch.dict(os.environ, SIMHARBOR_FAILURE_DIR=str(path)):
                self.execute(failure)
        self.assertFalse((self.root / "missing").exists())
        with patch.object(os, "getuid", return_value=self.folder.stat().st_uid + 1):
            self.execute(failure)
        self.folder.chmod(0o750)
        self.execute(failure)
        self.folder.chmod(0o700)
        for change in ({"jobId": "../bad"}, {"attempt": True}, {"attempt": 0}, {"attempt": "../bad"}):
            with self.subTest(change=change), patch.dict(self.job, change):
                self.execute(failure)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual(set(self.root.iterdir()), {alias, parent, self.folder})

    def test_existing_files_and_links_are_never_replaced(self):
        failure = Failure("FAIL", "Failed")
        self.log.write_bytes(b"retained")
        self.execute(failure)
        self.assertEqual(self.log.read_bytes(), b"retained")
        self.log.unlink()
        target = self.root / "target"
        self.log.symlink_to(target)
        self.execute(failure)
        self.assertTrue(self.log.is_symlink())
        self.assertFalse(target.exists())

    def test_io_errors_and_unexpected_exceptions_never_change_outcome_or_expose_arguments(self):
        with patch.object(cloud_worker, "_write_diagnostic", side_effect=OSError("full")):
            self.assertEqual(
                self.execute(Failure("FAIL", "Failed", 1)), ({"phase": "failed", "error": "FAIL"}, {})
            )
        self.assertEqual(
            self.execute(RuntimeError("untrusted exception args")),
            ({"phase": "blocked", "error": "WORKER_ERROR"}, {}),
        )
        self.assertNotIn("untrusted", self.log.read_text())
