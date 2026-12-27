"""Exercise the worker protocol without a Docker engine, simulator or SDK."""

import json
import os
import shutil
import signal
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from simharbor import build, cloud_runners, cloud_worker, workspace_compute, workspace_native
from simharbor.common import home
from simharbor.errors import Failure


class Client:
    def __init__(self, spec=None):
        spec = spec or {"kind": "inspect", "checks": [{"path": "hello.txt", "contains": "hi"}]}
        self.job = {
            "name": "project",
            "revision": "a" * 32,
            "kind": spec["kind"],
            "spec": spec,
            "jobId": "b" * 32,
            "worker": "one",
            "attempt": 1,
            "lease": "private-lease",
            "expires": time.time() + 30,
        }
        self.profile = {
            "role": "worker",
            "token": "private-token",
            "worker": "one",
            "kinds": [spec["kind"]],
            "leaseSeconds": 30,
            "name": self.job["name"],
            "at": self.job["revision"],
        }
        self.claim = Mock(return_value={"job": self.job})
        self.heartbeat = Mock(return_value={"expires": time.time() + 30})
        self.checkout_job = Mock(side_effect=self.checkout)
        self.finish = Mock(side_effect=self.publish)

    def call(self, operation, **kwargs):
        return {"worker.claim": self.claim, "worker.heartbeat": self.heartbeat}[operation](**kwargs)

    def checkout(self, job, dest):
        self.root = dest
        dest.mkdir()
        (dest / "hello.txt").write_text("hi")

    def publish(self, job, report, artifacts):
        self.report, self.artifacts = report, artifacts
        return {"jobId": job["jobId"], "phase": report["phase"]}


class WorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, SIMHARBOR_HOME=tmp.name, SIMHARBOR_INSPECT_ONLY="0")
        env.start()
        self.addCleanup(env.stop)
        self.client = Client()

    def reject(self, client, code="AUTH_FAILED"):
        with self.assertRaises(Failure) as error:
            cloud_worker.run(client, once=True)
        self.assertEqual(error.exception.code, code)
        client.finish.assert_not_called()

    def test_failed_native_cleanup_preserves_the_private_registration(self):
        active = []

        def leak(*args):
            registration = home() / "instances/owned/state.json"
            registration.parent.mkdir(parents=True)
            registration.write_text("{}")
            active.append(home())
            raise Failure("TEST_FAILED", "private test details", 1)

        client = Client({"kind": "ios"})
        try:
            with (
                patch.object(cloud_runners.sys, "platform", "darwin"),
                patch.object(cloud_runners, "_native", side_effect=leak),
            ):
                self.assertEqual(cloud_worker.run(client, once=True)["job"]["phase"], "blocked")
            self.assertEqual(client.report, {"phase": "blocked", "error": "STOP_INCOMPLETE", "stage": "cleanup"})
            self.assertTrue((active[0] / "instances/owned/state.json").exists())
            self.assertFalse(client.root.exists())
        finally:
            for root in active:
                if root.name.startswith("sh-native-"):
                    shutil.rmtree(root, ignore_errors=True)

    def test_failed_device_assertion_reports_only_one_based_step(self):
        steps = [{"op": "ui.wait", "args": {"label": "Ready"}}]
        client = Client({"kind": "ios", "steps": steps})
        details = {"failure": {"index": 0}, "steps": [{"observation": "PRIVATE"}]}
        with (
            patch.object(cloud_runners.sys, "platform", "darwin"),
            patch.object(
                cloud_runners,
                "run",
                side_effect=Failure("ASSERTION_FAILED", "a private diagnostic", 1, report=details),
            ),
        ):
            cloud_worker.run(client, once=True)
        self.assertEqual(client.report, {"phase": "failed", "error": "ASSERTION_FAILED", "failedStep": 1})

    def test_idle_and_completed_are_public_and_checkout_is_ephemeral(self):
        client = self.client
        del client.profile["name"], client.profile["at"]
        client.claim.side_effect = [{"job": None}, {"job": client.job}]
        with patch.dict(os.environ, SIMHARBOR_INSPECT_ONLY="1"):
            self.assertEqual(cloud_worker.run(client, once=True), {"job": None})
            client.claim.assert_called_once_with()
            client.checkout_job.assert_not_called()
            result = cloud_worker.run(client, once=True)
        self.assertEqual(result, {"job": {"jobId": client.job["jobId"], "phase": "completed"}})
        self.assertEqual(json.loads(client.artifacts["report.json"])["matched"], 1)
        self.assertFalse(client.root.parent.exists())
        self.assertNotIn("private-", str((result, client.report, client.artifacts)))

    def test_assignment_checked_before_download(self):
        for change in (
            {"kind": "exec"},
            {"spec": {"kind": "exec"}},
            {"name": "other"},
            {"revision": "c" * 32},
            {"worker": "other"},
        ):
            with self.subTest(change=change):
                client = Client()
                client.job.update(change)
                self.reject(client)
                client.checkout_job.assert_not_called()
        self.client.profile["jobId"] = "e" * 32
        self.reject(self.client)
        self.client.checkout_job.assert_not_called()
        client = Client({"kind": "exec", "argv": ["echo"]})
        with patch.dict(os.environ, SIMHARBOR_INSPECT_ONLY="1"):
            self.reject(client)
        del client.profile["at"]
        self.reject(client)
        client.claim.assert_not_called()
        with patch.object(cloud_runners.sys, "platform", "linux"):
            self.reject(Client({"kind": "cutleaf"}))

    def test_rejected_schema_and_runner_failure_are_sanitized(self):
        client = Client({"kind": "inspect", "argv": ["echo"]})
        self.assertEqual(cloud_worker.run(client, once=True)["job"]["phase"], "blocked")
        client.checkout_job.assert_not_called()
        for error, expected in (
            (Failure("NO_DEVICE", "/private-path", log="private-log"), "NO_DEVICE"),
            (ValueError("/private-path"), "WORKER_ERROR"),
        ):
            with patch.object(cloud_runners, "run", side_effect=error):
                cloud_worker.run(self.client, once=True)
            self.assertEqual(self.client.report, {"phase": "blocked", "error": expected})
            self.assertEqual(self.client.artifacts, {})

    def test_transient_reads_and_result_acknowledgement_do_not_repeat_execution(self):
        client = self.client
        unavailable = Failure("REMOTE_UNAVAILABLE", "offline")

        def checkout(job, dest):
            if client.checkout_job.call_count == 1:
                raise unavailable
            client.checkout(job, dest)

        client.checkout_job.side_effect = checkout
        client.finish.side_effect = [unavailable, {"phase": "completed", "lease": "private-lease"}]
        with patch.object(cloud_runners, "run", wraps=cloud_runners.run) as runner, patch("time.sleep"):
            self.assertEqual(cloud_worker.run(client, once=True), {"job": {"phase": "completed"}})
        runner.assert_called_once()
        self.assertNotIn("private-", str(runner.call_args))
        self.assertEqual(client.checkout_job.call_count, 2)
        self.assertEqual(client.finish.call_count, 2)
        self.assertEqual(client.finish.call_args_list[0], client.finish.call_args_list[1])

    def test_retry_budget_and_invalid_lease(self):
        self.client.checkout_job.side_effect = Failure("REMOTE_UNAVAILABLE", "offline")
        with patch("time.sleep"):
            self.reject(self.client, "REMOTE_UNAVAILABLE")
        self.assertEqual(self.client.checkout_job.call_count, 3)
        client = Client()
        client.job["expires"] = time.time() - 1
        self.reject(client, "LEASE_LOST")
        client.checkout_job.assert_not_called()

    @patch.object(cloud_worker, "MAX_HEARTBEAT_INTERVAL", 0.02)
    def test_heartbeat_covers_checkout_and_finish(self):
        client = self.client
        renewed = threading.Event()

        def beat(**kwargs):
            if client.heartbeat.call_count == 1:
                raise Failure("REMOTE_UNAVAILABLE", "temporary")
            renewed.set()
            return {"expires": time.time() + 30}

        def checkout(*args):
            self.assertTrue(renewed.wait(3))
            client.checkout(*args)

        def finish(*args):
            renewed.clear()
            self.assertTrue(renewed.wait(3))
            return client.publish(*args)

        client.heartbeat.side_effect = beat
        client.checkout_job.side_effect = checkout
        client.finish.side_effect = finish
        self.assertEqual(cloud_worker.run(client, once=True)["job"]["phase"], "completed")
        client.heartbeat.assert_called_with(jobId=client.job["jobId"], lease=client.job["lease"])

    @patch.object(cloud_worker, "MAX_HEARTBEAT_INTERVAL", 0.02)
    def test_revocation_during_checkout_prevents_execution_and_publication(self):
        client = self.client
        revoked = threading.Event()

        def beat(**kwargs):
            self.renewer = threading.current_thread()
            revoked.set()
            raise Failure("LEASE_LOST", "cancelled")

        def checkout(*args):
            client.checkout(*args)
            self.assertTrue(revoked.wait(3))
            self.renewer.join(3)

        client.heartbeat.side_effect = beat
        client.checkout_job.side_effect = checkout
        with patch.object(cloud_runners, "run") as runner:
            self.reject(client, "LEASE_LOST")
            runner.assert_not_called()
        self.assertFalse(client.root.exists())

    def test_daemon_recovers_and_drains_on_shutdown(self):
        stop = threading.Event()
        client = self.client
        client.claim.side_effect = [Failure("REMOTE_UNAVAILABLE", "offline"), {"job": client.job}]

        def checkout(*args):
            stop.set()
            client.checkout(*args)

        client.checkout_job.side_effect = checkout
        cloud_worker.run(client, stop=stop, interval=0.001)
        client.finish.assert_called_once()
        handler = signal.getsignal(signal.SIGTERM)
        self.assertEqual(cloud_worker.run_cli(Client(), once=True)["job"]["phase"], "completed")
        self.assertEqual(signal.getsignal(signal.SIGTERM), handler)

    def test_exec_passes_the_frozen_input_to_the_original_container_protocol(self):
        client = Client({"kind": "exec", "argv": ["cat", "hello.txt"], "outputs": ["out"], "size": "medium"})
        original = home()

        def docker(branch, revision, args, command):
            self.assertNotEqual(home(), original)
            self.assertEqual(args.size, "medium")
            with tempfile.TemporaryFile() as stream:
                workspace_compute.pack(stream, branch, revision, command, args.output, args.timeout)
                header = json.loads(stream.readline())
                self.assertEqual(header["argv"], ["cat", "hello.txt"])
                self.assertEqual(header["outputs"], ["out"])
                self.assertEqual(stream.read(), b"hi")
                self.assertNotIn("private-", str(header))
            return {"phase": "completed", "exitCode": 0}, {"out": b"hi"}, time.monotonic()

        with patch.object(workspace_compute, "docker", side_effect=docker):
            self.assertEqual(cloud_worker.run(client, once=True)["job"]["phase"], "completed")
        self.assertEqual(client.artifacts, {"out": b"hi"})
        self.assertEqual(home(), original)
        self.assertFalse((original / "workspaces").exists())

    def test_native_uses_disposable_homes_and_pinned_device_reference(self):
        original = home()
        cache = build.bazel_cache()

        def launch(project, ref, args, report, artifacts):
            self.device_home = home()
            self.assertNotEqual(home(), original)
            self.assertEqual(build.bazel_cache(), cache)
            self.assertIsNone(args.keep)
            self.assertEqual(ref["revision"], "a" * 32)
            self.assertEqual(ref["runId"], "b" * 32)
            self.assertEqual((project / "hello.txt").read_text(), "hi")
            report.update(launched=True, released=True)
            artifacts["screen.png"] = b"\x89PNG\r\n\x1a\n"
            return time.monotonic()

        for spec, method in (
            ({"kind": "ios"}, "ios"),
            ({"kind": "android", "package": "test.app"}, "android_run"),
        ):
            client = Client(spec)
            with (
                patch.object(cloud_runners.sys, "platform", "darwin"),
                patch.object(workspace_native, method, side_effect=launch),
            ):
                self.assertEqual(cloud_worker.run(client, once=True)["job"]["phase"], "completed")
            self.assertEqual(home(), original)
            self.assertFalse(self.device_home.exists())
