"""A local operator chooses both the revision and the permitted host jobs."""

import hashlib
import io
import json
import os
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from simharbor import cloud_jobs, sandbox, sandbox_run
from simharbor.common import encode
from simharbor.errors import Failure

REV = "b" * 32
EXAMPLES = Path(__file__).resolve().parents[1] / "examples/cloud"


class NativeRunTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.out = self.base / "results"
        self.home = self.base / "profile"
        self.home.mkdir(mode=0o700)
        params = patch.dict(
            os.environ,
            {
                "SIMHARBOR_CLOUD_HOME": str(self.home),
                "SIMHARBOR_CLOUD_PROFILE": "unused",
                "SIMHARBOR_TOKEN": "private-value",
                "SIMHARBOR_HOME": str(self.base / "registry"),
                "SIMHARBOR_URL": "unused",
            },
        )
        params.start()
        self.addCleanup(params.stop)

    def cli(self, *options):
        with (
            patch.object(sys, "platform", "darwin"),
            redirect_stdout(io.StringIO()) as output,
            redirect_stderr(io.StringIO()),
        ):
            status = sandbox.main([*map(str, options), "--out", str(self.out)])
        self.assertNotIn("private-value", output.getvalue())
        return status, json.loads(output.getvalue())

    def test_files_are_explicit_not_commands(self):
        spec = self.base / "job.json"
        for invalid in (
            {"kind": "exec", "argv": ["echo", "not-native"]},
            {"kind": "ios", "argv": ["foo"]},
            {"kind": "harmony", "package": "dev.app.sample", "target": "not-a-worker-input"},
        ):
            spec.write_text(encode(invalid))
            status, reply = self.cli("run", "--spec", spec, "-p", self.base)
            self.assertEqual(status, 2)
            self.assertEqual(reply["error"]["code"], "INVALID_ARGUMENT")
        spec.write_text('{"kind":"ios"}')
        self.assertEqual(self.cli("run", "--spec", spec, "--spec", spec)[0], 2)
        self.assertEqual(self.cli("run", "--spec", spec, "--offline")[0], 2)
        self.assertFalse(self.out.exists())

    def test_non_running_local_install_never_uses_remote_agent(self):
        status, reply = self.cli("cutleaf")
        self.assertEqual(status, 3)
        self.assertEqual(reply["error"]["code"], "NOT_RUNNING")

    def test_reviewed_job_and_bytes_are_fixed_before_the_first_request(self):
        app = self.base / "Garden"
        with redirect_stdout(io.StringIO()) as created:
            self.assertEqual(sandbox.main(["new", str(app)]), 0)
        self.assertEqual(json.loads(created.getvalue())["data"]["bundle"], "dev.example.garden")
        options = ["-p", str(app), "--platform", "ios"]
        with redirect_stdout(io.StringIO()) as preview:
            self.assertEqual(sandbox.main(["check", *options]), 0)
        digest = json.loads(preview.getvalue())["data"]["digest"]
        source = app / "ios/Sources/App.swift"
        reviewed = source.read_bytes()
        with patch.object(sandbox_run, "_owner") as owner:
            for wrong in ("0" * 64, "invalid"):
                self.assertNotEqual(self.cli("run", *options, "--expect", wrong)[0], 0)
            self.assertEqual(
                self.cli("run", "-p", app, "--expect", digest)[1]["error"]["code"], "DIGEST_MISMATCH"
            )
            source.write_text("local edit")
            self.assertEqual(self.cli("run", *options, "--expect", digest)[1]["error"]["code"], "DIGEST_MISMATCH")
            owner.assert_not_called()
        source.write_bytes(reviewed)
        client = Mock()
        client.publish.return_value = {"revision": REV}

        def owner():
            source.write_text("changed after approval")
            return client

        with (
            patch.object(sandbox_run, "_owner", side_effect=owner),
            patch.object(sandbox_run, "_batch", return_value={"ios": {"job": {"jobId": "1" * 32}}}) as batch,
            patch.object(sandbox_run, "_collect", return_value={}),
        ):
            status, response = self.cli("run", *options, "--expect", digest)
        self.assertEqual(status, 0, response)
        self.assertEqual(response["data"]["digest"], digest)
        name, entries = client.publish.call_args.args
        self.assertIsInstance(entries, tuple)
        self.assertEqual({p: body for p, body, _ in entries}["ios/Sources/App.swift"], reviewed)
        self.assertEqual(batch.call_args.args[1:3], (name, REV))
        self.assertEqual(list(batch.call_args.args[3]), ["ios"])
        client.upload.assert_not_called()

    def test_pinned_revision_requires_local_jobs_and_never_uploads(self):
        remote = ("run", "--workspace", "existing", "--at", REV)
        explicit = ("--spec", EXAMPLES / "ios-starter.json")
        with patch.object(sandbox_run, "_owner") as owner:
            for options in (
                (),
                (*explicit, "--expect", "f" * 64),
                (*explicit, "-p", self.base),
                (*explicit, "--exclude", "private"),
            ):
                self.assertEqual(self.cli(*remote, *options)[0], 2)
            owner.assert_not_called()
            with patch.object(sandbox_run, "_batch", side_effect=Failure("STOP_HERE", "test")) as batch:
                self.assertEqual(self.cli(*remote, *explicit)[1]["error"]["code"], "STOP_HERE")
            self.assertEqual(batch.call_args.args[1:3], ("existing", REV))
            owner.return_value.upload.assert_not_called()
            owner.return_value.publish.assert_not_called()

    def test_view_batch_status_requires_the_local_owner_and_never_starts_a_worker(self):
        client = Mock()
        client.call.return_value = {"batches": []}
        with (
            patch.object(sandbox_run, "_owner", return_value=client),
            redirect_stdout(io.StringIO()),
            patch.object(sandbox_run, "_work") as work,
        ):
            self.assertEqual(sandbox.main(["status", "--recent", "3"]), 0)
            client.call.assert_called_once_with("job.batchStatus", limit=3)
            self.assertEqual(sandbox.main(["status", "--batch-id", REV]), 0)
            client.call.assert_called_with("job.batchStatus", batchId=REV)
            self.assertEqual(sandbox.main(["status", "--batch-id", "other"]), 2)
            work.assert_not_called()

    def test_only_xcode_profile_has_cutleaf_xctests(self):
        for profile in ("xcode", "bazel"):
            specs = sandbox_run._specs(
                Mock(action="cutleaf", profile=profile, offline=False, crop="1:1", look="mono")
            )
            self.assertEqual(specs["ios"]["test"], profile == "xcode")
            self.assertTrue(specs["ios"]["debug"])
            self.assertTrue(specs["android"]["test"])

    def test_work_invocations_have_pinned_scopes_and_do_not_inherit_owner_environment(self):
        env = sandbox_run._environment(
            Mock(
                parallel_boots=False,
                device_limit=2,
                allow_harmony_window=True,
                allow_unsigned_emulator=True,
                keep_failure_log=False,
            )
        )
        self.assertEqual(env["SIMHARBOR_BOOT_ROOT"], str(self.home.resolve()))
        self.assertEqual(env["SIMHARBOR_DEVICE_ROOT"], str(self.home.resolve()))
        self.assertEqual(env["SIMHARBOR_DEVICE_LIMIT"], "2")
        self.assertEqual(env["SIMHARBOR_HARMONY_WINDOW"], "1")
        for key in ("SIMHARBOR_CLOUD_PROFILE", "SIMHARBOR_TOKEN", "SIMHARBOR_URL"):
            self.assertNotIn(key, env)
        job = {"kind": "harmony", "revision": REV, "jobId": "a" * 32}
        with patch.object(sandbox_run.subprocess, "run") as invoke:
            invoke.return_value.stdout = encode({"ok": True, "data": job}).encode()
            sandbox_run._work(job, env)
            argv = invoke.call_args.args[0]
            self.assertEqual(invoke.call_args.kwargs["env"]["PYTHONDONTWRITEBYTECODE"], "1")
            self.assertEqual(argv[2:6], ["work", job["jobId"], "--at", REV])
            self.assertNotIn("private-value", str(argv))
            invoke.return_value.stdout = b"not a receipt"
            with self.assertRaises(Failure):
                sandbox_run._work(job, env)

    def test_failure_logging_is_explicit_and_private(self):
        args = Mock(
            parallel_boots=True,
            device_limit=1,
            allow_harmony_window=False,
            allow_unsigned_emulator=False,
            keep_failure_log=False,
        )
        with patch.dict(os.environ, SIMHARBOR_FAILURE_DIR="/unused"):
            self.assertNotIn("SIMHARBOR_FAILURE_DIR", sandbox_run._environment(args))
            self.assertNotIn("SIMHARBOR_BOOT_ROOT", sandbox_run._environment(args))
            self.assertEqual(sandbox_run._environment(args)["SIMHARBOR_DEVICE_LIMIT"], "1")
            args.keep_failure_log = True
            folder = Path(sandbox_run._environment(args)["SIMHARBOR_FAILURE_DIR"])
        self.assertEqual(folder, self.home.resolve() / "diagnostics")
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        folder.chmod(0o755)
        with self.assertRaises(Failure):
            sandbox_run._environment(args)

    def test_device_limit_only_affects_the_local_runner(self):
        with patch.object(sandbox_run, "main", return_value=0) as main:
            for explicit, limit in (([], 3), (["--device-limit", "1"], 1), (["--device-limit", "2"], 2)):
                sandbox.main(["cutleaf", "--out", str(self.out), *explicit])
                args = main.call_args.args[0]
                self.assertEqual(args.device_limit, limit)
                self.assertNotIn("device_limit", str(sandbox_run._specs(args)))
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                sandbox.main(["cutleaf", "--out", str(self.out), "--device-limit", "0"])

    def test_crop_is_pinned_on_every_platform_and_the_default_keeps_legacy_job_ids(self):
        with patch.object(sandbox_run, "main", return_value=0) as main:
            for crop, suite in (
                ("1:1", "cutleaf-v1"),
                ("4:5", "cutleaf-feed-v1"),
                ("4:3", "cutleaf-classic-v1"),
                ("16:9", "cutleaf-wide-v1"),
                ("9:16", "cutleaf-portrait-v1"),
            ):
                for args in [[], ["--crop", crop]] if crop == "1:1" else [["--crop", crop]]:
                    sandbox.main(["cutleaf", "--out", str(self.out), *args])
                    specs = sandbox_run._specs(main.call_args.args[0])
                    self.assertEqual(set(specs), {"ios", "android", "harmony"})
                    self.assertEqual({s["suite"] for s in specs.values()}, {suite})
                sandbox.main(["cutleaf", "--out", str(self.out), "--look", "amber", "--crop", crop])
                specs = sandbox_run._specs(main.call_args.args[0])
                self.assertEqual({s["suite"] for s in specs.values()}, {cloud_jobs.AMBER_SUITES[crop]})
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                sandbox.main(["cutleaf", "--out", str(self.out), "--crop", "5:4"])

    def test_distinct_native_workers_share_exact_revision_and_one_failure_cannot_mask_others(self):
        tasks = {}
        client = Mock()

        def call(operation, **kw):
            if operation == "job.batch":
                for kind in kw["specs"]:
                    uid = str(len(tasks) + 1) * 32
                    tasks[uid] = {
                        "name": kw["name"],
                        "revision": kw["at"],
                        "jobId": uid,
                        "kind": kind,
                        "phase": "queued",
                    }
                return {row["kind"]: row for row in tasks.values()}
            self.assertEqual(operation, "job.result")
            row = tasks[kw["jobId"]]
            if row["kind"] == "harmony":
                return {
                    "job": dict(row, phase="blocked"),
                    "report": {"error": "NO_LINE", "stage": "debug", "stderr": "private-value"},
                }
            return {"job": dict(row, phase="completed")}

        client.call.side_effect = call
        barrier = threading.Barrier(3, timeout=10)
        seen = []

        def work(job, env):
            barrier.wait()
            seen.append((job["name"], job["revision"], job["kind"]))

        specs = sandbox_run._specs(Mock(action="cutleaf", profile="xcode", offline=True, crop="1:1", look="mono"))
        with patch.object(sandbox_run, "_work", side_effect=work), redirect_stderr(io.StringIO()):
            with self.assertRaises(Failure) as raised:
                sandbox_run._batch(client, "sample", REV, specs, {})
        self.assertEqual(sorted(seen), sorted(("sample", REV, k) for k in cloud_jobs.MOBILE))
        err = raised.exception
        self.assertEqual(err.code, "RUN_INCOMPLETE")
        self.assertEqual(err.details["failures"], {"harmony": {"error": "NO_LINE", "stage": "debug"}})
        self.assertEqual(set(err.details["jobs"]), set(cloud_jobs.MOBILE))
        self.assertRegex(err.details["batchId"], "^[a-f0-9]{32}$")

    def test_replay_after_lost_ack_only_launches_queued_jobs_and_reconciles_receipts(self):
        client = Mock()
        batch = "a" * 32
        specs = {"ios": {"kind": "ios"}, "harmony": {"kind": "harmony", "package": "dev.demo.app"}}
        jobs = {
            k: {"name": "sample", "revision": REV, "jobId": str(i) * 32, "kind": k, "phase": "queued"}
            for i, k in enumerate(specs, 1)
        }
        jobs["ios"]["phase"] = "verified"
        submissions = []

        def call(operation, **kw):
            if operation == "job.batch":
                submissions.append(kw)
                if len(submissions) == 1:
                    raise Failure("REMOTE_UNAVAILABLE", "lost acknowledgement", 3)
                return jobs
            self.assertEqual(operation, "job.result")
            row = next(j for j in jobs.values() if j["jobId"] == kw["jobId"])
            return {"job": dict(row, phase="verified")}

        client.call.side_effect = call
        with (
            patch.object(sandbox_run, "_work", side_effect=Failure("WORKER_EXITED", "lost reply", 3)) as work,
            redirect_stderr(io.StringIO()),
        ):
            result = sandbox_run._batch(client, "sample", REV, specs, {}, batch)
        work.assert_called_once_with(jobs["harmony"], {})
        self.assertEqual(set(result), set(specs))
        self.assertEqual(submissions, [{"name": "sample", "at": REV, "specs": specs, "requestId": batch}] * 2)
        self.assertEqual(self.cli("cutleaf", "--batch-id", batch)[0], 2)

    def test_submission_failure_reports_retry_input_and_does_not_dispatch_workers(self):
        client = Mock()
        client.call.side_effect = Failure("STALE_WORKSPACE", "stale", 3)
        with (
            patch.object(sandbox_run, "_work") as work,
            redirect_stderr(io.StringIO()),
            self.assertRaises(Failure) as err,
        ):
            sandbox_run._batch(client, "sample", REV, {"ios": {"kind": "ios"}}, {}, "f" * 32)
        work.assert_not_called()
        self.assertEqual(client.call.call_count, 1)
        self.assertEqual(err.exception.details, {"workspace": "sample", "revision": REV, "batchId": "f" * 32})

    def test_only_complete_results_are_published(self):
        client = Mock()
        png = b"\x89PNG\r\n\x1a\n"
        receipt = {
            "job": {"kind": "ios", "jobId": "c" * 32, "current": True, "attempt": 1},
            "report": {"phase": "completed", "launched": True, "released": True},
            "artifacts": {"screen.png": {"bytes": len(png), "sha256": hashlib.sha256(png).hexdigest()}},
        }
        client.artifact.return_value = png + b"wrong bytes"
        with self.assertRaises(Failure):
            sandbox_run._collect(client, {"ios": {"kind": "ios"}}, {"ios": receipt}, self.out)
        self.assertFalse(self.out.exists())
        client.artifact.return_value = png
        for fields in ({"sha256": "0" * 64}, {"bytes": len(png) + 1}, {"bytes": True}):
            with patch.dict(receipt["artifacts"]["screen.png"], fields), self.assertRaises(Failure):
                sandbox_run._collect(client, {"ios": {"kind": "ios"}}, {"ios": receipt}, self.out)
            self.assertFalse(self.out.exists())
        sandbox_run._collect(
            client, {"ios": {"kind": "ios"}}, {"ios": receipt}, self.out, identity=("sample", REV, "d" * 32)
        )
        self.assertEqual((self.out / "ios/screen.png").read_bytes(), client.artifact.return_value)
        self.assertIn("ios/screen.png", (self.out / "index.html").read_text())
        self.assertEqual(json.loads((self.out / "ios/receipt.json").read_text()), receipt)
        with self.assertRaises(Failure):
            sandbox_run._collect(client, {"ios": {"kind": "ios"}}, {"ios": receipt}, self.out)

    def test_reference_jobs_validate_and_are_distinct(self):
        for prefix in ("starter", "speed"):
            for kind in cloud_jobs.MOBILE:
                spec = json.loads((EXAMPLES / (kind + "-" + prefix + ".json")).read_text())
                self.assertEqual(cloud_jobs.validate(spec)["kind"], kind)
        with patch.object(sandbox_run, "run", return_value={"agreement": {"passed": False}}):
            status, reply = self.cli("cutleaf")
            self.assertEqual(status, 1)
            self.assertFalse(reply["data"]["agreement"]["passed"])
