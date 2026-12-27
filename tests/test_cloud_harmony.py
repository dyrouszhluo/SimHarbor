"""Exercise the private HDC and one-shot worker without touching host devices."""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

from simharbor import cloud_harmony as worker
from simharbor import harmony_device as device
from simharbor.cloud_jobs import validate
from simharbor.errors import Failure
from tests.base import Case

BUNDLE = "dev.simharbor.cutleaf"
OWNER = "p472\nn127.0.0.1:43210"
BOOT = call("shell", "param", "get", "bootevent.boot.completed")
PACKAGES = call("shell", "bm", "dump", "-a")
SCREEN = {"hw.lcd.single.width": "1320", "hw.lcd.single.height": "2856"}


class HarmonyWorkerTests(Case):
    def setUp(self):
        super().setUp()
        self.home = self.root / "private"
        self.home.mkdir()
        self.config = {
            "tools": {k: str(self.root / k) for k in ("hdc", "emulator", "hvigorw", "ohpm", "sdk")},
            "java": str(self.root / "jdk"),
            "version": worker.VERSION,
            "window": False,
            "unsigned": True,
            "imageRoot": str(self.root / "images"),
        }
        self.hdc = self.config["tools"]["hdc"]
        self.environment = {
            "HOME": str(self.root),
            "SIMHARBOR_HOME": str(self.root / "local"),
            "SIMHARBOR_HARMONY_PROFILE": str(self.root / "profile"),
            "OHOS_HDC_SERVER_PORT": "19999",
            "PATH": "/bin",
        }
        sockets = MagicMock()
        self.socket = sockets.socket.return_value.__enter__.return_value
        self.socket.getsockname.return_value = ("127.0.0.1", 43210)
        self.clock = Mock()
        self.clock.monotonic.side_effect = range(700)
        self.listener = OWNER
        self.handshakes = []
        self.server = Mock(pid=472)
        self.server.poll.return_value = None
        self.launch = Mock(return_value=self.server)
        self.stop = Mock()
        self.phone = Mock()
        self.phone._command.side_effect = ["true", "ID: 100:\n  com.ohos.launcher", "", "", ""]
        self.phone.screen.return_value = (b"screen", {})
        self.device = Mock(return_value=self.phone)
        self.instance = Mock(file=self.home / "harmony/emulator.json")
        self.instance.current.return_value = SCREEN
        self.instance.stop.return_value = {"state": "stopped"}
        self.manager = Mock()
        self.manager.capabilities.return_value = {"headless": True}
        self.manager.create.side_effect = self.create
        self.manager.Managed.return_value = self.instance
        built = {"bundle": BUNDLE, "variant": "unsigned", "hap": "entry.hap", "sha256": "f" * 64}
        self.build = Mock(return_value=built)
        for change in (
            patch.dict(os.environ, self.environment, clear=True),
            patch.object(worker, "socket", sockets),
            patch.object(worker, "time", self.clock),
            patch.object(worker, "tempfile", SimpleNamespace(mkdtemp=Mock(return_value=self.home))),
            patch.object(worker, "run", side_effect=self.command),
            patch.object(worker.subprocess, "Popen", self.launch),
            patch.object(worker, "stop_process", self.stop),
            patch.object(worker, "settings", return_value=self.config),
            patch.object(worker.harmony_tools, "build", self.build),
            patch.object(worker, "harmony_emulator", self.manager),
            patch.object(worker, "Device", self.device),
        ):
            change.start()
            self.addCleanup(change.stop)

    def create(self, paths, product, version, images):
        self.assertEqual(
            (paths, product, version, images),
            (self.config["tools"], "phone", worker.VERSION, self.root / "images"),
        )
        self.assertEqual(os.environ["SIMHARBOR_HOME"], str(self.home))
        self.assertEqual(os.environ["TMPDIR"], str(self.home / "tmp") + os.sep)
        self.assertEqual(os.environ["HOME"], self.environment["SIMHARBOR_HARMONY_PROFILE"])
        self.instance.file.parent.mkdir()
        self.instance.file.write_text("{}")

    def command(self, argv, **options):
        self.assertEqual(os.environ["OHOS_HDC_SERVER_PORT"], "43210")
        if argv[0] == "/usr/sbin/lsof":
            self.assertEqual(str(argv[argv.index("-p") + 1]), "472")
            self.assertIn("-iTCP:43210", argv)
            self.assertIn("-sTCP:LISTEN", argv)
            return self.listener
        self.assertEqual(argv, [self.hdc, "-p", "list", "targets", "-v"])
        self.handshakes.append(argv)
        return "[Empty]"

    def job(self):
        spec = validate(
            {
                "kind": "harmony",
                "package": BUNDLE,
                "subdir": "harmony",
                "installDeps": True,
                "steps": [
                    {"op": "ui.tap", "args": {"target": "speed_175x"}},
                    {"op": "ui.wait", "args": {"label": "00:04.57"}},
                ],
            }
        )
        (self.root / "harmony").mkdir()
        try:
            return worker.run_harmony(self.root, spec, {"jobId": "a" * 32})
        finally:
            self.assertEqual(dict(os.environ), self.environment)

    def test_connector_refuses_foreign_or_extra_listeners_without_contacting_server(self):
        for i, output in enumerate(
            (None, "p473\nn127.0.0.1:43210", "p472\nn127.0.0.1:19999", OWNER + "\nn*:43210", OWNER + "\np473")
        ):
            with self.subTest(output=output):
                self.listener = output
                folder = self.home / str(i)
                folder.mkdir()
                self.clock.monotonic.side_effect = [0, 1, 36]
                with self.assertRaises(Failure) as error, worker._connector(self.hdc, folder):
                    self.fail("Unverified HDC listener")
                self.assertEqual(error.exception.code, "HDC_START")
                self.assertEqual(dict(os.environ), self.environment)
                self.stop.assert_called_once_with(self.server)
                self.stop.reset_mock()
        self.assertFalse(self.handshakes)

    def test_server_exit_at_handshake_does_not_provision_a_phone(self):
        def exit_after_list(argv, **options):
            result = self.command(argv, **options)
            if argv[0] == self.hdc:
                self.server.poll.return_value = 0
            return result

        with patch.object(worker, "run", side_effect=exit_after_list):
            self.raises("HDC_START", self.job)
        self.manager.create.assert_not_called()
        self.stop.assert_called_once_with(self.server)
        self.assertFalse(self.home.exists())

    def test_private_clients_pin_port_and_never_start_another_server(self):
        serial = "127.0.0.1:10003"
        env = {"OHOS_HDC_SERVER_PORT": "43210"}
        with patch.object(device, "hdc_path", return_value=self.hdc), patch.object(device, "run") as invoke:
            target = device.Device(serial, BUNDLE)
            invoke.side_effect = [serial + " TCP Connected", "force stop process successfully.", "[Empty]"]
            with worker._connector(self.hdc, self.home):
                self.assertTrue(target.stop()["stopped"])
            self.assertEqual(device.targets(self.hdc), [])
            self.assertEqual(
                invoke.call_args_list,
                [
                    call([self.hdc, "-p", "list", "targets", "-v"], env=env, timeout=10),
                    call(
                        [self.hdc, "-p", "-t", serial, "shell", "aa", "force-stop", BUNDLE], env=env, timeout=25
                    ),
                    call([self.hdc, "list", "targets", "-v"], timeout=10),
                ],
            )
        self.assertEqual(dict(os.environ), self.environment)

    def test_server_port_pid_and_tool_are_required_after_the_handshake(self):
        with worker._connector(self.hdc, self.home), patch.object(device, "run") as invoke:
            self.raises("HDC_LOST", device.targets, self.hdc + "-changed")
            with patch.dict(os.environ, OHOS_HDC_SERVER_PORT="19999"):
                self.raises("HDC_LOST", device.targets, self.hdc)
            for output in (None, "p473\nn127.0.0.1:43210", OWNER + "\nn*:43210"):
                with self.subTest(output=output), patch.object(self, "listener", output):
                    self.raises("HDC_LOST", device.targets, self.hdc)
            self.server.poll.return_value = 0
            self.raises("HDC_LOST", device.targets, self.hdc)
            invoke.assert_not_called()
        self.stop.assert_called_once_with(self.server)

    def test_listener_change_after_listing_blocks_the_targeted_command(self):
        serial = "127.0.0.1:10003"

        def listed(*args, **kwargs):
            self.listener = "p473\nn127.0.0.1:43210"
            return serial + " TCP Connected"

        with (
            patch.object(device, "hdc_path", return_value=self.hdc),
            patch.object(device, "run", side_effect=listed) as invoke,
        ):
            with worker._connector(self.hdc, self.home):
                self.raises("HDC_LOST", device.Device(serial, BUNDLE).stop)
            invoke.assert_called_once()
            self.assertEqual(invoke.call_args.args[0], [self.hdc, "-p", "list", "targets", "-v"])

    def test_exit_during_client_run_disallows_success_and_still_releases_phone(self):
        def lose_server(*args, **kwargs):
            self.server.poll.return_value = 1
            return "[Empty]"

        self.instance.start.side_effect = lambda window: device.targets(self.hdc)
        with patch.object(device, "run", side_effect=lose_server):
            self.raises("HDC_LOST", self.job)
        self.device.assert_not_called()
        self.instance.stop.assert_called_once()
        self.stop.assert_called_once_with(self.server)
        self.assertFalse(self.home.exists())

    def test_cold_boot_waits_for_both_boot_event_and_user_packages(self):
        self.phone._command.side_effect = [
            Failure("TIMEOUT", "slow HDC"),
            "false",
            "true",
            "ID: 0:",
            "true",
            Failure("HDC_ERROR", "bm unavailable"),
            "true",
            "ID: 100:",
            "",
            "",
            "",
        ]
        worker._ready(self.phone, self.instance)
        self.assertEqual(
            self.phone._command.call_args_list,
            [
                BOOT,
                BOOT,
                BOOT,
                PACKAGES,
                BOOT,
                PACKAGES,
                BOOT,
                PACKAGES,
                call("shell", "power-shell", "timeout", "-o", "1800000"),
                call("shell", "power-shell", "wakeup"),
                call("shell", "uitest", "uiInput", "swipe", 660, 2499, 660, 571, 3400),
            ],
        )

    def test_timeout_or_lost_ownership_never_injects_input(self):
        for answer, code in [
            ("false", "BOOT_TIMEOUT"),
            (Failure("EMULATOR_BLOCKED", "lost owner"), "EMULATOR_BLOCKED"),
        ]:
            with self.subTest(code=code):
                self.clock.monotonic.side_effect = [0, 1, 301]
                self.phone._command.side_effect = [answer]
                self.raises(code, worker._ready, self.phone, self.instance)
                self.assertEqual(self.phone._command.call_args_list, [BOOT])
                self.phone.reset_mock()

    def test_private_server_and_managed_device_are_released_after_flow(self):
        report, files = self.job()
        self.socket.bind.assert_called_once_with(("127.0.0.1", 0))
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0], [self.hdc, "-s", "127.0.0.1:43210", "-m"])
        self.assertTrue(self.launch.call_args.kwargs["start_new_session"])
        self.assertEqual(len(self.handshakes), 1)
        self.instance.start.assert_called_once_with(False)
        self.device.assert_called_once_with("@managed", BUNDLE)
        self.phone.install.assert_called_once_with(
            "entry.hap", allow_unsigned_emulator=True, expected_sha256="f" * 64
        )
        self.phone.launch.assert_called_once_with("EntryAbility")
        self.assertEqual(report["flow"], {"steps": 2, "assertions": 1})
        self.assertEqual(files, {"screen.png": b"screen"})
        self.assertTrue(report["released"])
        self.instance.stop.assert_called_once()
        self.stop.assert_called_once_with(self.server)
        self.assertFalse(self.home.exists())

    def test_failed_start_still_stops_both_owned_processes(self):
        self.instance.start.side_effect = Failure("EMULATOR_BLOCKED", "timeout")
        exc = self.raises("EMULATOR_BLOCKED", self.job)
        self.assertEqual(exc.details["stage"], "device")
        self.device.assert_not_called()
        self.instance.stop.assert_called_once()
        self.stop.assert_called_once_with(self.server)
        self.assertFalse(self.home.exists())

    def test_failed_assertion_preserves_progress_but_releases_phone(self):
        self.phone.interact.side_effect = [None, Failure("UI_TIMEOUT", "missing label")]
        exc = self.raises("UI_TIMEOUT", self.job)
        self.assertEqual(exc.details["stage"], "flow")
        self.assertEqual(exc.details["report"], {"steps": ["ui.tap"], "assertions": 0})
        self.phone.screen.assert_not_called()
        self.instance.stop.assert_called_once()
        self.stop.assert_called_once_with(self.server)
        self.assertFalse(self.home.exists())

    def test_unconfirmed_stop_retains_recovery_record_and_reports_cleanup_failure(self):
        self.instance.stop.return_value = {"state": "running"}
        exc = self.raises("STOP_INCOMPLETE", self.job)
        self.assertEqual(exc.details["stage"], "cleanup")
        self.assertTrue(self.instance.file.is_file())
        self.stop.assert_called_once_with(self.server)

    def test_unsigned_hap_requires_operator_opt_in_before_provisioning(self):
        self.config["unsigned"] = False
        exc = self.raises("UNSIGNED_HAP", self.job)
        self.assertEqual(exc.details["stage"], "build")
        self.launch.assert_not_called()
        self.manager.create.assert_not_called()
        self.assertFalse(self.home.exists())
