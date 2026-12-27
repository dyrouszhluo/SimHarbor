"""Exercise native project selection without starting a toolchain or device."""

import os
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

from simharbor import cloud_jobs, cloud_runners, workspace_cli, workspace_store
from simharbor.errors import Failure
from tests.base import Case


class StageTests(Case):
    def test_cutleaf_releases_the_preview_before_xctest_takes_over(self):
        from simharbor import workspace_native as native

        session = Mock()
        report, files, order = {}, {}, []

        def call(operation):
            order.append(operation)
            return {"run": {"build": {"id": "app"}}, "app.terminate": {}, "test": {"tests": {"passedTests": 5}}}[
                operation
            ]

        session.call.side_effect = call
        args = SimpleNamespace(
            keep=None, profile="xcode", test=True, suite=cloud_jobs.CUTLEAF, debug=True, touchrig=True
        )
        config = {"kind": "xcode", "touchrig": ["runtime"]}
        with (
            patch("simharbor.workspace.configure", return_value=config),
            patch("simharbor.session.provision", return_value=session),
            patch("simharbor.cloud_cutleaf.ios", side_effect=lambda *a, **kw: order.append("collect")),
        ):
            native.ios(self.root, {"runId": "a" * 32}, args, report, files)
        self.assertEqual(order, ["run", "collect", "app.terminate", "test"])
        self.assertEqual(report["tests"], {"passedTests": 5})
        self.assertTrue(report["released"])

    def test_observed_worker_denial_fences_the_next_device_even_before_heartbeat(self):
        from simharbor import cloud_worker
        from simharbor import workspace_native as native

        key = {"jobId": "c" * 32, "kind": "android", "lease": "test"}
        started = Mock()
        cleanup = Mock()

        def run(*args):
            try:
                native.progress("device_wait")
                with native.stage("device"), native.boot_slot():
                    started()
            finally:
                native.progress("cleanup")
                cleanup()

        with patch.object(cloud_worker.cloud_runners, "run", run):
            for error in ("LEASE_LOST", "ACCESS_DENIED", "AUTH_FAILED"):
                client = Mock()
                client.call.side_effect = [{}, Failure(error, "denied", 3)]
                self.raises(error, cloud_worker._runner, client, key, self.root, {}, {}, check_lease=Mock())
                started.assert_not_called()
            self.assertEqual(cleanup.call_count, 3)
            client.call.side_effect = [{}, Failure("REMOTE_UNAVAILABLE", "offline", 3)]
            cloud_worker._runner(client, key, self.root, {}, {}, check_lease=Mock())
            started.assert_called_once()

    def test_live_device_limit_releases_a_slot_even_on_failure(self):
        from simharbor import workspace_native as native

        waiting = Event()
        observed = []

        def update(stage):
            observed.append(stage)
            waiting.set()

        def third():
            with native.observe_stages(update), native.device_slot():
                observed.append("live")

        env = {"SIMHARBOR_DEVICE_ROOT": str(self.root), "SIMHARBOR_DEVICE_LIMIT": "2"}
        with patch.dict(os.environ, env), ThreadPoolExecutor(1) as pool, native.device_slot():
            with self.assertRaisesRegex(Failure, "lost device"), native.device_slot():
                pending = pool.submit(third)
                self.assertTrue(waiting.wait(5))
                self.assertEqual(observed, ["device_wait"])
                raise Failure("DEVICE_ERROR", "lost device", 3)
            pending.result(timeout=5)
            self.assertEqual(observed, ["device_wait", "device", "live"])
            with native.device_slot():
                pass

    def test_lease_loss_while_waiting_prevents_provisioning_and_releases_locks(self):
        from simharbor import workspace_native as native

        def launch():
            with native.device_slot():
                self.fail("lost lease must not boot a device")

        observed = []
        guard = Mock(side_effect=[None, Failure("LEASE_LOST", "cancelled", 3)])
        with patch.dict(os.environ, SIMHARBOR_DEVICE_ROOT=str(self.root), SIMHARBOR_DEVICE_LIMIT="1"):
            with native.device_slot(), native.observe_stages(observed.append, check_lease=guard):
                self.raises("LEASE_LOST", launch)
            self.assertEqual(observed, ["device_wait"])
            guard = Mock(side_effect=[None, Failure("LEASE_LOST", "cancelled after acquisition", 3)])
            with native.observe_stages(observed.append, check_lease=guard):
                self.raises("LEASE_LOST", launch)
            with native.device_slot():
                pass

    def test_bounded_wait_never_retries_a_device_operation(self):
        from simharbor import workspace_native as native

        with patch.dict(os.environ, SIMHARBOR_DEVICE_ROOT=str(self.root), SIMHARBOR_DEVICE_LIMIT="1"):
            with native.device_slot(), patch.object(native.time, "monotonic", side_effect=[0, 0, 0, 3601]):
                with self.assertRaises(Failure) as err, native.device_slot():
                    self.fail("device limit reached")
                self.assertEqual(err.exception.code, "BUSY")
                self.assertEqual(err.exception.details["stage"], "device_wait")

    def test_boot_contention_shows_wait_then_device_and_only_one_boot(self):
        from simharbor import workspace_native as native

        # Harmony reports device directly. The two other adapters nest a device stage.
        def exercise(nested):
            observed = []
            waiting = Event()

            def update(name):
                observed.append(name)
                if name == "boot_wait":
                    waiting.set()

            def attempt():
                with native.observe_stages(update):
                    if nested:
                        with native.stage("device"), native.boot_slot():
                            observed.append("boot")
                    else:
                        native.progress("device")
                        with native.boot_slot():
                            observed.append("boot")

            with patch.dict(os.environ, SIMHARBOR_BOOT_ROOT=str(self.root)), ThreadPoolExecutor(1) as pool:
                with native.boot_slot():
                    work = pool.submit(attempt)
                    self.assertTrue(waiting.wait(5))
                    self.assertEqual(observed, ["device", "boot_wait"])
                work.result(timeout=5)
                self.assertEqual(observed, ["device", "boot_wait", "device", "boot"])
                observed.clear()
                attempt()
                self.assertEqual(observed, ["device", "boot"])

        for nested in (False, True):
            with self.subTest(nested=nested):
                exercise(nested)

    def test_device_busy_is_not_a_wait_for_the_boot_slot(self):
        from simharbor import workspace_native as native

        observed = []
        with patch.dict(os.environ, SIMHARBOR_BOOT_ROOT=str(self.root)), native.observe_stages(observed.append):
            with self.assertRaises(Failure) as err, native.stage("device"), native.boot_slot():
                raise Failure("BUSY", "Already in use", 3)
            self.assertEqual(err.exception.details["stage"], "device")
            self.assertEqual(observed, ["device"])

    def test_nested_progress_restores_parent_and_is_optional(self):
        from simharbor import cloud_worker
        from simharbor import workspace_native as native

        def app(*_):
            with native.stage("timeline"):
                with native.stage("debug"):
                    pass
            native.progress("cleanup")
            native.progress("cleanup")
            native.progress("unexpected")
            return "done"

        client = Mock()
        key = {"jobId": "f" * 32, "kind": "ios", "lease": "not-real"}
        with patch.object(cloud_worker.cloud_runners, "run", app):
            self.assertEqual(cloud_worker._runner(client, key, self.root, {}, {}), "done")
            native.progress("speed")
            self.assertEqual(
                [item.kwargs["stage"] for item in client.call.call_args_list],
                ["timeline", "debug", "timeline", "cleanup"],
            )
            client.reset_mock()
            client.call.side_effect = Failure("REMOTE_UNAVAILABLE", "offline", 3)
            self.assertEqual(cloud_worker._runner(client, key, self.root, {}, {}), "done")
            client.call.assert_called_once_with(
                "worker.progress", jobId=key["jobId"], lease=key["lease"], stage="timeline"
            )


class AndroidModuleTests(Case):
    def setUp(self):
        super().setUp()
        self.parser = ArgumentParser()
        workspace_cli.register(self.parser.add_subparsers())
        self.source = self.root / "original"
        (self.source / "settings.gradle.kts").write_text('include(":mobile")')
        self.rev = workspace_store.initialize("demo", self.source)["revision"]
        device = patch("simharbor.android_device.Device")
        self.device = device.start().return_value
        self.addCleanup(device.stop)
        self.device.state = {}
        self.device.create.side_effect = Failure("STOP_BEFORE_BUILD", "Device setup intercepted.")

    def test_cloud_job_forwards_the_module_to_device_creation(self):
        job = {"name": "demo", "revision": self.rev, "jobId": "a" * 32}
        for options in ({}, {"module": "mobile-ui"}):
            with self.subTest(options=options):
                spec = cloud_jobs.validate({"kind": "android", "package": "test.app", **options})
                self.raises("STOP_BEFORE_BUILD", cloud_runners._native, self.source, spec, job)
                self.device.create.assert_called_once_with(ANY, "test.app", module=options.get("module", "app"))
                self.device.create.reset_mock()

    def test_local_flag_is_android_only_and_validated_before_device_creation(self):
        def launch(platform, *options):
            args = self.parser.parse_args(["workspace", "run", "demo", "--platform", platform, *options])
            return workspace_cli.handle(args, [])

        self.raises("INVALID_ARGUMENT", launch, "ios", "--module", "mobile")
        self.raises("INVALID_ARGUMENT", launch, "android", "--package", "test.app", "--module", "sub/app")
        self.device.create.assert_not_called()
        self.raises("STOP_BEFORE_BUILD", launch, "android", "--package", "test.app", "--module", "mobile")
        self.device.create.assert_called_once_with(ANY, "test.app", module="mobile")
