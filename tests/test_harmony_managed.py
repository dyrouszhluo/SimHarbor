"""Offline DevEco 6.1.1 ownership and readiness checks. No sockets or processes."""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

from simharbor import harmony_device as device
from simharbor import harmony_emulator as em
from simharbor.common import encode, parse_json, write_json
from simharbor.errors import Failure
from tests.base import Case

SERIAL = "127.0.0.1:10003"
OTHER = "USB1234 USB Connected\n127.0.0.1:10001 TCP Connected"
VERSION = "HarmonyOS 6.1.1(24)"


class ManagedPhoneTests(Case):
    def setUp(self):
        super().setUp()
        self.paths = {"emulator": str(self.root / "Emulator"), "hdc": "fake-hdc", "devecocli": None}
        self.images = self.root / "offline"
        system = self.images / "system-image/HarmonyOS-24/phone_all_arm64"
        system.mkdir(parents=True)
        (system / "system.img").write_bytes(b"fixture")
        self.row = {}
        self.hdc = OTHER
        self.launch = ""
        self.listener = "p462\nn" + SERIAL
        self.transitions = []
        self.lose_stop_response = False
        self.exit_on_stop = True
        self.events = []
        self.process = Mock(pid=462)
        self.process.poll.return_value = None
        self.bound = MagicMock()
        self.bound.bind.side_effect = [OSError("occupied"), None]
        sockets = MagicMock()
        sockets.socket.return_value.__enter__.return_value = self.bound
        clock = Mock()
        clock.monotonic.side_effect = range(500)
        for change in (
            patch.object(em, "sys", SimpleNamespace(platform="darwin")),
            patch.object(em, "socket", sockets),
            patch.object(em, "time", clock),
            patch.object(em, "threading", Mock()),
            patch.object(
                em, "secrets", Mock(randbelow=Mock(side_effect=[1, 2, 3]), token_hex=lambda n: "a" * (2 * n))
            ),
            patch.object(em.subprocess, "Popen", side_effect=self.start_process),
            patch.object(em, "run", side_effect=self.command),
            patch.object(device, "run", side_effect=self.command),
            patch.object(device, "tools", return_value=self.paths),
        ):
            change.start()
            self.addCleanup(change.stop)
        em.create(self.paths, "phone", VERSION, self.images)
        self.managed = em.Managed(self.paths)

    def start_process(self, argv, **options):
        args = list(map(str, argv))
        self.assertEqual(
            args,
            [
                self.paths["emulator"],
                "-start",
                self.row["name"],
                "-instancePath",
                self.row["instancePath"],
                "-hdcport",
                "10003",
                "-imageRoot",
                str(self.images),
                "-noWindow",
            ],
        )
        self.assertTrue(options["start_new_session"])
        self.launch = " ".join(args)
        self.row["isRunning"] = "true"
        return self.process

    def command(self, argv, **options):
        args = list(map(str, argv))
        self.events.append(args)
        exe, action = args[:2]
        if exe == self.paths["emulator"]:
            if action == "-help":
                return "-list -create -start -stop -noWindow"
            if action == "-create":
                self.assertEqual(args[3:7], ["-deviceType", "phone", "-osVersion", VERSION])
                destination = argv[args.index("-instancePath") + 1]
                (destination / args[2]).mkdir()
                self.row = {
                    "name": args[2],
                    "uuid": "managed-24",
                    "deviceType": "phone",
                    "instancePath": str(destination),
                    "imageRoot": str(self.images),
                    "isRunning": "false",
                    "hw.hdc.port": "notset",
                }
                return ""
            if action == "-list":
                if not self.row:
                    return " [Empty]\n"
                self.assertEqual(
                    args[2:],
                    ["-details", "-instancePath", self.row["instancePath"], "-imageRoot", str(self.images)],
                )
                if self.launch and self.transitions:
                    step = self.transitions.pop(0)
                    if isinstance(step, Failure):
                        raise step
                    return encode([{**self.row, "isRunning": step}])
                return encode([self.row])
            if action == "-stop":
                self.assertEqual(args[2:], [self.row["name"], "-instancePath", self.row["instancePath"]])
                self.row["isRunning"] = False
                if self.exit_on_stop:
                    self.process.poll.return_value = 0
                if self.lose_stop_response:
                    raise Failure("TIMEOUT", "lost response")
                return ""
        if exe == "/bin/ps":
            self.assertEqual(args[args.index("-p") + 1], "462")
            return self.launch if self.process.poll() is None else None
        if exe == "/usr/sbin/lsof":
            self.assertIn("-iTCP:10003", args)
            self.assertEqual(args[args.index("-p") + 1], "462")
            return self.listener
        if exe == self.paths["hdc"]:
            if args[1:] == ["list", "targets", "-v"]:
                return self.hdc
            if args[1:] == ["tconn", SERIAL]:
                self.hdc = OTHER + "\n" + SERIAL + " TCP Connected"
                return "Connect OK"
            if args[1:] == ["-t", SERIAL, "shell", "aa", "force-stop", "dev.simharbor.cutleaf"]:
                return "force stop process successfully."
        self.fail(f"Unexpected emulator or HDC command: {args}")

    def test_empty_inventory_notset_port_and_transient_cold_inventory(self):
        self.assertEqual(self.managed.status()["state"], "stopped")
        self.transitions = [Failure("TIMEOUT", "busy host", 4), False, "true"]
        self.assertEqual(self.managed.start(False)["target"], SERIAL)
        self.assertEqual(self.bound.bind.call_args_list, [call(("127.0.0.1", 10002)), call(("127.0.0.1", 10003))])
        self.assertEqual(self.events.count(["fake-hdc", "tconn", SERIAL]), 1)
        target = device.Device("@managed", "dev.simharbor.cutleaf")
        self.assertTrue(target.stop()["stopped"])
        self.assertEqual(self.managed.stop()["state"], "stopped")
        self.assertFalse(any("USB1234" in event or "127.0.0.1:10001" in event for event in self.events))

    def test_private_cold_start_pins_hdc_for_tconn_and_inventory(self):
        server = Mock()
        server.poll.return_value = None
        port = {"OHOS_HDC_SERVER_PORT": "43210"}
        calls = []

        def client(argv, **options):
            self.assertEqual(argv[:2], ["fake-hdc", "-p"])
            self.assertEqual(options["env"], port)
            calls.append(argv[2:])
            return self.command([argv[0], *argv[2:]], **options)

        with patch.dict(os.environ, port), patch.object(device, "run", side_effect=client):
            with device.private_server("fake-hdc", "43210", server, lambda: True):
                self.assertEqual(self.managed.start(False)["target"], SERIAL)
                self.assertEqual(self.managed.stop()["state"], "stopped")
        self.assertEqual(calls.count(["tconn", SERIAL]), 1)
        self.assertIn(["list", "targets", "-v"], calls)

    def test_recheck_that_reports_stopped_does_not_complete_start(self):
        self.transitions = [True, False, True, True]
        result = self.managed.start(False)
        self.assertEqual((result["state"], result["target"]), ("running", SERIAL))

    def test_lost_stop_response_only_retries_inventory(self):
        self.managed.start(False)
        timeout = Failure("TIMEOUT", "slow inventory")
        self.transitions = [timeout, True, timeout, "true", False]
        self.lose_stop_response = True
        self.events.clear()
        self.assertEqual(self.managed.stop()["state"], "stopped")
        self.assertEqual(sum(args[1] == "-stop" for args in self.events), 1)
        self.assertEqual(self.transitions, [])

    def test_failed_launch_waits_for_inventory_before_stopping_its_own_phone(self):
        self.transitions = [Failure("COMMAND_FAILED", "busy host"), False, "true"]
        self.raises("COMMAND_FAILED", self.managed.start, False)
        self.events.clear()
        self.assertEqual(self.managed.stop()["state"], "stopped")
        self.assertEqual(self.transitions, [])
        self.assertEqual(sum(cmd[1] == "-stop" for cmd in self.events), 1)
        actions = [cmd[1] for cmd in self.events if cmd[0] == self.paths["emulator"]]
        self.assertEqual(actions, ["-list", "-list", "-stop", "-list"])

    def test_separate_cli_never_restarts_or_releases_while_launcher_is_live(self):
        self.managed.start(False)
        other_cli = em.Managed(self.paths)
        self.row["isRunning"] = "false"
        self.events.clear()
        self.raises("EMULATOR_BLOCKED", other_cli.status)
        self.raises("EMULATOR_BLOCKED", other_cli.start, False)
        self.raises("EMULATOR_BLOCKED", other_cli.stop)
        self.assertTrue(other_cli.file.is_file())
        self.assertFalse(any(cmd[1] in ("-stop", "-t") for cmd in self.events))
        self.process.poll.return_value = 0
        self.assertEqual(other_cli.stop()["state"], "stopped")

    def test_no_success_or_second_power_off_if_launcher_outlives_stop(self):
        self.managed.start(False)
        self.exit_on_stop = False
        self.lose_stop_response = True
        self.events.clear()
        self.raises("EMULATOR_BLOCKED", self.managed.stop)
        self.assertTrue(self.managed.file.exists())
        self.assertEqual(sum(cmd[1] == "-stop" for cmd in self.events), 1)
        self.assertEqual(sum(cmd[1] == "-list" for cmd in self.events), 1)

    def test_delayed_launcher_exit_and_failed_cli_need_fresh_inventory(self):
        self.managed.start(False)
        self.events.clear()
        self.exit_on_stop = False
        self.transitions = [True, Failure("COMMAND_FAILED", "still closing"), False]

        def partial(argv, **options):
            result = self.command(argv, **options)
            if argv[1] == "-stop":
                self.process.poll.side_effect = [None] * 68 + [0, 0, 0]
                raise Failure("COMMAND_FAILED", "lost acknowledgment")
            return result

        with patch.object(em, "run", side_effect=partial):
            self.assertEqual(self.managed.stop()["state"], "stopped")
        self.assertEqual(self.transitions, [])
        self.assertEqual(sum(cmd[1] == "-stop" for cmd in self.events), 1)
        self.assertEqual(sum(cmd[1] == "-list" for cmd in self.events), 3)

    def test_changed_identity_after_stop_still_blocks_release(self):
        self.managed.start(False)
        self.events.clear()

        def changed(argv, **options):
            result = self.command(argv, **options)
            if argv[1] == "-stop":
                self.row["uuid"] = "another-phone"
            return result

        with patch.object(em, "run", side_effect=changed):
            self.raises("EMULATOR_BLOCKED", self.managed.stop)
        self.assertEqual(sum(cmd[1] == "-stop" for cmd in self.events), 1)
        self.assertTrue(self.managed.file.is_file())

    def test_transient_stopped_row_cannot_authorize_a_rebound_listener(self):
        self.managed.start(False)
        self.transitions = ["false", True]
        self.listener = "p999\nn" + SERIAL
        self.events.clear()
        self.raises("EMULATOR_BLOCKED", self.managed.stop)
        self.assertFalse(any(cmd[1] in ("-stop", "-t") for cmd in self.events))
        self.assertTrue(self.managed.file.is_file())

    def test_pending_launch_with_no_record_cannot_be_discarded_or_signalled(self):
        def persist(path, value):
            if path.name == "launcher.json":
                raise OSError("disk full")
            write_json(path, value)

        with patch.object(em, "write_json", side_effect=persist), self.assertRaises(OSError):
            self.managed.start(False)
        self.row["isRunning"] = False
        self.events.clear()
        self.raises("EMULATOR_BLOCKED", self.managed.stop)
        self.assertFalse(any(cmd[1] == "-stop" for cmd in self.events))
        self.assertTrue(self.managed.file.is_file())

    def test_unknown_running_state_cannot_be_treated_as_stopped(self):
        for state in (None, "unknown", 0, 1):
            with self.subTest(state=state), patch.dict(self.row, {"isRunning": state}):
                self.raises("EMULATOR_BLOCKED", self.managed.status)
                self.raises("EMULATOR_BLOCKED", self.managed.stop)
                self.raises("EMULATOR_BLOCKED", self.managed.start, False)
        self.assertFalse(self.launch)
        self.assertFalse(any(cmd[1] == "-stop" for cmd in self.events))

    def test_cannot_act_on_rebound_port_pid_or_replaced_launcher(self):
        self.managed.start(False)
        target = device.Device("@managed", "dev.simharbor.cutleaf")
        marker = self.managed.directory / "launcher.json"
        saved = parse_json(marker.read_bytes())
        self.events.clear()

        def reject():
            self.raises("EMULATOR_BLOCKED", target.stop)
            self.raises("EMULATOR_BLOCKED", self.managed.stop)

        for change in ({"uuid": "reused"}, {"port": 10001}, {"pid": True}):
            with self.subTest(change=change):
                write_json(marker, {**saved, **change})
                reject()
        write_json(marker, saved)
        with patch.object(self, "launch", self.launch.replace("10003", "10001")):
            reject()
        for output in (
            None,
            "p463\nn" + SERIAL,
            "p462\nn*:10003",
            "p462\nn127.0.0.1:10001",
            self.listener + "\nn127.0.0.1:10003",
        ):
            with self.subTest(output=output), patch.object(self, "listener", output):
                reject()
        with patch.dict(self.row, {"hdcPort": "10001"}):
            reject()
        self.assertFalse(any(cmd[1] in ("-t", "-stop", "tconn") for cmd in self.events))

    def test_no_device_shell_on_missing_ambiguous_or_non_tcp_target(self):
        self.managed.start(False)
        target = device.Device("@managed", "dev.simharbor.cutleaf")
        self.events.clear()
        for state in (
            "[Empty]",
            OTHER,
            SERIAL + " USB Connected",
            SERIAL + " TCP Unauthorized",
            (SERIAL + " TCP Connected\n") * 2,
        ):
            with self.subTest(state=state), patch.object(self, "hdc", state):
                self.raises("EMULATOR_BLOCKED", target.stop)
        self.assertFalse(any(cmd[1] == "-t" for cmd in self.events))
