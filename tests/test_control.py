import json
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from simharbor import devices, history, host, session, worker
from simharbor.common import checked_name, locked, parse_json
from simharbor.errors import Failure
from simharbor.session import Session
from tests.base import Case


class ControlTests(Case):
    def test_invalid_json(self):
        for data in ('{"a":1,"a":2}', "[NaN]", "1e999", r'"\ud800"', b"\xff", '{"x":'):
            self.raises("INVALID_JSON", parse_json, data)

    def test_names_are_one_component(self):
        for name in ("..", "a/b", "-x", "file\n", "foo ", "/tmp", 3, "", None, "a" * 41):
            self.raises("INVALID_ARGUMENT", checked_name, name)
        self.assertEqual(checked_name("x-3_A"), "x-3_A")

    def test_instance_and_label_check(self):
        device = self.state
        udid = device["udid"]
        self.raises("DEVICE_MISSING", devices.verify, device, {})
        self.assertEqual(devices.verify(device, {}, True), "Missing")
        self.raises("OWNERSHIP_MISMATCH", devices.verify, device, {udid: {"name": "Personal"}})
        with (
            patch("simharbor.devices.inventory", return_value={udid: {"name": "Personal"}}),
            patch("simharbor.devices.sim") as sim,
        ):
            self.raises("OWNERSHIP_MISMATCH", session.manage, "alpha", "rm", True)
            self.raises("OWNERSHIP_MISMATCH", Session("alpha").call, "boot")
            sim.assert_not_called()

    def test_stale_connection_cannot_address_new_instance(self):
        handle = Session("alpha")
        self.sandbox("alpha")
        self.raises("INSTANCE_CHANGED", handle.state)
        self.raises("INSTANCE_CHANGED", handle.call, "events")

    def test_copy_delete_requires_explicit_discard(self):
        with patch("simharbor.devices.inventory", return_value={}):
            self.raises("COPY_PROTECTED", session.manage, "alpha", "rm")
            self.assertTrue(self.work.is_dir())
            result = session.manage("alpha", "rm", discard=True)
        self.assertEqual(result["udid"], self.state["udid"])
        self.assertFalse(self.work.exists())

    def test_removal_skips_links_and_handles_read_only_bazel_folders(self):
        source = self.root / "original"
        mode = source.stat().st_mode
        (source / "keep").write_text("original")
        (self.work / "link").symlink_to(source, target_is_directory=True)
        (self.work / "Sources").chmod(0o555)
        session.remove_contents(devices.path_for("alpha"))
        self.assertEqual((source / "keep").read_text(), "original")
        self.assertEqual(stat.S_IMODE(mode), stat.S_IMODE(source.stat().st_mode))

    def test_scoped_session_rejects_host_or_disabled_commands(self):
        for op in ("rm", "fork", "shell", "debug", "agent.verify", "agent.patch", "test", "build", "review.show"):
            self.raises("UNAVAILABLE", host.bound("alpha", device_only=True).call, op)
        self.raises("UNAVAILABLE", host.bound("alpha").call, "agent.patch")

    def test_launch_argument_with_secret_not_forwarded_to_shell(self):
        with (
            patch("simharbor.devices.verify"),
            patch("simharbor.host.idle"),
            patch("simharbor.runtime.launch") as launch,
        ):
            handle = Session("alpha")
            self.raises("INVALID_ARGUMENT", host.launch, handle, ["bad-var=value"], [], False)
            host.launch(handle, ["LOCALE=en_US"], ["--literal", "$HOME"], False)
            self.assertEqual(
                launch.call_args.kwargs,
                {"env": {"LOCALE": "en_US"}, "arguments": ["--literal", "$HOME"], "wait": False},
            )

    def test_device_profile_resolution(self):
        profiles = [
            {
                "id": "com.runtime.1",
                "version": "20.0",
                "models": [{"id": "p1", "name": "iPad One"}, {"id": "f1", "name": "iPhone One"}],
            }
        ]
        self.assertEqual(devices.resolve(profiles)[1]["id"], "f1")
        self.assertEqual(devices.resolve(profiles, "p1", "20.0")[1]["name"], "iPad One")
        self.raises("PROFILE_MISSING", devices.resolve, profiles, "p1", "21")

    def test_lock_serializes_local_threads(self):
        gate = threading.Event()
        order = []

        def writer(index):
            gate.wait()
            with locked("alpha", timeout=3):
                order.append(("open", index))
                order.append(("close", index))

        with ThreadPoolExecutor(max_workers=3) as pool:
            tasks = [pool.submit(writer, index) for index in range(4)]
            gate.set()
            for job in tasks:
                job.result()
        self.assertEqual(len(order), 8)
        for i in range(0, 8, 2):
            self.assertEqual(order[i + 1], ("close", order[i][1]))

    def test_reconnect_test_runner_when_pid_changes(self):
        self.state["installed"] = {"pid": 68, "bundleId": "dev.demo"}
        devices.save(self.state)
        broker = worker.Broker("alpha", self.state["id"])
        old = broker.ui = Mock(bundle="dev.demo", pid=34)
        old.process.poll.return_value = None
        with patch("simharbor.worker.require_alive"), patch("simharbor.worker.XCTest") as constructor:
            constructor.return_value.execute.return_value = {"ok": True}
            broker.handle({"instance": self.state["id"], "kind": "ui", "command": {"action": "tree"}})
            old.close.assert_called_once()
            old.execute.assert_not_called()
            constructor.return_value.execute.assert_called_once()

    def test_debug_launch_validates_before_restarting(self):
        from simharbor.session import dispatch

        with (
            patch("simharbor.session.idle"),
            patch("simharbor.worker.debug") as debug,
            patch("simharbor.worker.rpc"),
            patch("simharbor.runtime.launch") as launch,
        ):
            self.raises(
                "INVALID_ARGUMENT",
                dispatch,
                self.state,
                "debug",
                {"action": "launch", "params": {"breakpoints": [{"path": "Sources/Missing.swift", "line": 1}]}},
            )
            launch.assert_not_called()
            dispatch(self.state, "debug", {"action": "launch"})
            launch.assert_called_once_with(self.state, wait=True)
            debug.assert_called_once_with(self.state, "attach", {"stopOnEntry": True})

    def test_cannot_mutate_while_stopped(self):
        exc = self.raises("DEBUGGER_STOPPED", worker.require_running, {"state": "stopped", "stopId": "a"})
        self.assertEqual(exc.details["written"], "unknown")


class ReceiptTests(Case):
    def test_deduplicates_concurrent_actions_without_exposing_input(self):
        deliveries = []

        def invoke(index):
            with locked("alpha"):
                return history.execute(
                    self.state,
                    "ui.type",
                    {"target": "field", "text": "private input"},
                    "once",
                    lambda: deliveries.append(index) or {"ok": True},
                )

        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(invoke, range(4)))
        self.assertEqual(len(deliveries), 1)
        self.assertEqual(sum(r["replayed"] for r in responses), 3)
        events = history.events(self.state)
        self.assertNotIn("private input", json.dumps(events))
        self.assertEqual(len(events["events"]), 1)
        self.raises("REQUEST_CONFLICT", history.execute, self.state, "ui.tap", {}, "once", lambda: {})

    def test_unknown_outcome_survives_interruption(self):
        def interrupted():
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            history.execute(self.state, "ui.type", {}, "x", interrupted)
        result = self.raises("OUTCOME_UNKNOWN", history.execute, self.state, "ui.type", {}, "x", interrupted)
        self.assertEqual(result.details["written"], "unknown")
        self.assertEqual(history.events(self.state)["events"][0]["outcome"], "pending")

    def test_preserve_failure_receipts(self):
        def action():
            raise Failure("NETWORK_ERROR", "Unknown result", 4, written="unknown")

        self.raises("NETWORK_ERROR", history.execute, self.state, "runtime.perform", {}, "id", action)
        replay = self.raises("NETWORK_ERROR", history.execute, self.state, "runtime.perform", {}, "id", self.fail)
        self.assertTrue(replay.details["replayed"])
        self.assertEqual(replay.details["written"], "unknown")
        self.assertEqual(replay.exit_code, 4)
        for value in ("", 0, "a b", "oops/", "x" * 97):
            self.raises("INVALID_ARGUMENT", history.execute, self.state, "runtime.perform", {}, value, self.fail)
