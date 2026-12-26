"""No device, network, entitlement or provider credentials required."""

import io
import runpy
import sys
from unittest.mock import Mock, call, patch

from simharbor import cli, contract, flows, history, host, interactions, notifications
from simharbor.common import encode, parse_json
from simharbor.errors import Failure
from simharbor.session import Session
from tests.base import Case


class NotificationTests(Case):
    def setUp(self):
        super().setUp()
        self.bundle = "dev.simharbor.Relay"
        self.state["installed"] = {"name": "Relay", "bundleId": self.bundle}
        self.payload = {"aps": {"alert": {"title": "Arrival", "body": "已到达"}}, "flight": "RL204"}

    def push(self, payload):
        return interactions.interaction(self.state, "app.push", {"payload": payload})

    def command(self, *args):
        return cli.handle(cli.parser().parse_args(["push", "alpha", *args]), [])

    def test_fixture_json_stdin_and_alert_use_same_scoped_operation(self):
        file = self.root / "flight.apns"
        file.write_text(encode(self.payload))
        with (
            patch.object(cli, "Session") as session,
            patch.object(notifications.sys, "stdin", Mock(buffer=io.BytesIO(file.read_bytes()))),
        ):
            for args in (("--file", str(file)), ("--json", file.read_text()), ("--file", "-")):
                self.command(*args, "--request-id", "first")
                session.return_value.call.assert_called_with("app.push", {"payload": self.payload}, "first")
            self.command("--alert", "Hello", "--title", "Test")
            session.return_value.call.assert_called_with(
                "app.push", {"payload": {"aps": {"alert": {"title": "Test", "body": "Hello"}}}}, None
            )

    def test_reject_invalid_cli_input_before_device_action(self):
        file = self.root / "oversized.apns"
        file.write_bytes(b" " * 65537)
        with patch.object(cli, "Session") as session:
            for args in (
                ("--alert", " "),
                ("--json", "[]"),
                ("--json", '{"payload":{"aps":{}}}'),
                ("--json", "{}", "--title", "unused"),
                ("--file", str(self.root)),
                ("--file", str(file)),
            ):
                self.raises("INVALID_ARGUMENT", self.command, *args)
            for data in ('{"aps":{},"aps":{}}', '{"aps":{"alert":NaN}}', "@not-a-file"):
                self.raises("INVALID_JSON", self.command, "--json", data)
            with patch("sys.stderr"), self.assertRaises(SystemExit):
                self.command("--file", "-", "--alert", "conflict")
            session.return_value.call.assert_not_called()

    def test_pinned_target_custom_fields_and_private_receipts(self):
        payload = {**self.payload, notifications.TARGET: self.bundle}
        with patch.object(interactions, "sim") as sim:

            def send():
                return history.execute(
                    self.state, "app.push", {"payload": payload}, "same", lambda: self.push(payload)
                )

            receipt = send()
            self.assertTrue(send()["replayed"])
            self.assertTrue(receipt["accepted"])
            self.assertNotIn("RL204", encode(receipt))
            self.assertNotIn("RL204", encode(history.events(self.state)))
            sim.assert_called_once_with(
                "push", self.state["udid"], self.bundle, "-", stdin=encode(self.payload).encode()
            )
            self.assertEqual(payload[notifications.TARGET], self.bundle)
            self.raises("BUNDLE_MISMATCH", self.push, {**payload, notifications.TARGET: "com.example.other"})
            self.assertEqual(sim.call_count, 1)

    def test_condensed_utf8_boundary_excludes_simulator_metadata(self):
        payload = {"aps": {"alert": "测试"}}
        payload["aps"]["alert"] += "x" * (4096 - len(encode(payload).encode()))
        payload[notifications.TARGET] = self.bundle
        with patch.object(interactions, "sim") as sim:
            self.assertEqual(self.push(payload)["bytes"], 4096)
            payload["aps"]["alert"] += "好"
            failure = self.raises("PUSH_TOO_LARGE", self.push, payload)
            self.assertEqual(failure.details["size"], 4099)
            self.assertEqual(sim.call_count, 1)

    def test_invalid_aps_values_are_rejected_before_simctl_or_any_flow_step(self):
        with patch.object(interactions, "sim") as sim:
            for aps in (
                None,
                1,
                [],
                {},
                {"alert": []},
                {"alert": {"body": 1}},
                {"badge": True},
                {"badge": -1},
                {"sound": {}},
                {"content-available": True},
                {"thread-id": 5},
                {"mutable-content": 2},
            ):
                payload = {"aps": aps}
                self.raises("INVALID_ARGUMENT", self.push, payload)
                steps = [{"op": "app.launch"}, {"op": "app.push", "args": {"payload": payload}}]
                self.raises("INVALID_ARGUMENT", flows.validate_steps, steps)
            self.state["installed"] = None
            self.raises("NO_APP", self.push, self.payload)
            sim.assert_not_called()

    def test_provider_error_never_echoes_payload_or_invents_confirmation(self):
        with patch.object(interactions, "sim", side_effect=Failure("COMMAND_FAILED", "payload", detail="RL204")):
            failure = self.raises("PUSH_REJECTED", self.push, self.payload)
            self.assertNotIn("RL204", encode(failure.public()))
            self.assertEqual(failure.details["written"], "unknown")

    def test_system_controls_are_bounded_and_cannot_inject_a_target_or_claim_a_verdict(self):
        for op, args in (
            ("app.push", {"file": "/tmp/body.apns"}),
            ("ui.notificationPermission", {"decision": "allow", "appName": "Settings"}),
            ("ui.openNotification", {"title": ""}),
            ("device.biometric", {"action": "-p other"}),
            ("device.textSize", {"size": "increment"}),
            ("device.increaseContrast", {"enabled": "false"}),
        ):
            self.raises("INVALID_ARGUMENT", Session("alpha").call, op, args)
        steps = [
            {"op": "app.push", "args": {"payload": self.payload}},
            {"op": "ui.openNotification", "args": {"title": "Arrival"}},
        ]
        self.raises("INVALID_ARGUMENT", flows.validate_steps, steps, acceptance=True)
        steps.append({"op": "ui.wait", "args": {"target": "bag.destination", "label": "Carousel B7"}})
        flows.validate_steps(steps, acceptance=True)
        with patch.object(interactions, "rpc") as rpc:
            interactions.interaction(self.state, "ui.openNotification", {"title": "Arrival"})
            rpc.assert_called_once_with(
                self.state, "ui", command={"action": "openNotification", "title": "Arrival", "appName": "Relay"}
            )
        for step in steps[:2]:
            op = contract.OPS[step["op"]]
            self.assertTrue(op.writes)
            self.assertEqual(op.scope, "device")

    def test_setting_readback_and_biometric_signals_use_only_fixed_commands(self):
        udid = self.state["udid"]
        with patch.object(interactions, "sim", side_effect=["", "small"]) as sim:
            self.raises(
                "SETTING_UNCONFIRMED", interactions.interaction, self.state, "device.textSize", {"size": "large"}
            )
            self.assertEqual(
                sim.call_args_list,
                [
                    call("ui", udid, "content_size", "large"),
                    call("ui", udid, "content_size", check=False),
                ],
            )
        with patch.object(interactions, "sim") as sim:
            interactions.biometric(udid, "touchNoMatch")
            self.raises("INVALID_ARGUMENT", interactions.biometric, udid, "com.apple.unrelated")
            sim.assert_called_once_with(
                "spawn", udid, "notifyutil", "-p", "com.apple.BiometricKit_Sim.fingerTouch.nomatch"
            )

    def test_silent_update_and_localized_alert_remain_valid(self):
        for aps in (
            {"content-available": 1},
            {"alert": {"loc-key": "ARRIVAL", "loc-args": ["Seattle"]}, "sound": "default", "badge": 0},
        ):
            self.assertEqual(parse_json(notifications.encoded_payload({"aps": aps})), {"aps": aps})

    def test_smoke_never_replays_an_uncertain_system_tap_or_treats_an_accepted_push_as_delivery(self):
        with patch.object(sys, "path", sys.path.copy()):
            exercise = runpy.run_path(str(host.ROOT / "scripts/smoke-notifications"))["exercise"]
        for uncertain in (False, True):
            box = Mock()
            receipt = Failure("NOTIFICATION_NOT_FOUND", "Missing", 1, written="unknown" if uncertain else "none")
            permission = Mock(side_effect=[receipt, {"ok": True}])

            def respond(op, args=None, *unused, permission=permission):
                if op == "ui.notificationPermission":
                    return permission()
                if op == "screenshot":
                    return {"path": str(host.ROOT / "examples/Relay/arrival.apns")}
                if op == "ui.wait" and args["target"] == "alerts.received":
                    raise Failure("ASSERTION_FAILED", "No delivery.", 1)
                return {"ok": True, "accepted": True}

            box.call.side_effect = respond
            expected = "NOTIFICATION_NOT_FOUND" if uncertain else "ASSERTION_FAILED"
            self.raises(expected, exercise, box, self.root, {"observed": [], "captures": []})
            self.assertEqual(permission.call_count, 1 if uncertain else 2)
            ops = [item.args[0] for item in box.call.call_args_list]
            self.assertNotIn("ui.openNotification", ops)
            self.assertEqual(ops.count("app.push"), 0 if uncertain else 1)
