"""Process and development settings are pinned to one managed iOS instance."""

from unittest.mock import Mock, call, patch

from simharbor import cli, contract, ios_tools, runtime
from simharbor.errors import Failure
from tests.base import Case


class LocalControlsTests(Case):
    def setUp(self):
        super().setUp()
        self.bundle = "dev.simharbor.Relay"
        self.state["installed"] = {"bundleId": self.bundle}
        self.udid = self.state["udid"]
        self.session = Mock()
        self.session.name = "alpha"
        self.session.state.return_value = self.state

    def command(self, name, *args):
        flags = cli.parser().parse_args([name, "alpha", *args])
        with patch.object(ios_tools.devices, "verify", return_value="Booted"), patch.object(ios_tools, "idle"):
            return ios_tools.local(self.session, flags)

    def test_notify_names_are_scoped_and_set_is_read_back(self):
        name = self.bundle + ".refresh"
        base = ("spawn", self.udid, "notifyutil")
        with patch.object(ios_tools, "sim", side_effect=["", name + " 17", name + " 17", ""]) as sim:
            self.assertEqual(self.command("notify", "set", "refresh", "17")["state"], 17)
            self.assertEqual(self.command("notify", "get", "refresh")["state"], 17)
            self.assertTrue(self.command("notify", "post", "refresh")["posted"])
            self.assertEqual(
                sim.call_args_list,
                [
                    call(*base, "-s", name, "17"),
                    call(*base, "-g", name),
                    call(*base, "-g", name),
                    call(*base, "-p", name),
                ],
            )
        with patch.object(ios_tools, "sim", side_effect=["", name + " 0"]):
            self.raises("NOTIFY_UNCONFIRMED", self.command, "notify", "set", "refresh", "17")

    def test_defaults_use_explicit_scalar_types_and_never_write_while_running(self):
        base = ("spawn", self.udid, "defaults", "write", self.bundle, "item")
        with (
            patch.object(runtime, "process_status", return_value={"state": "running"}) as status,
            patch.object(ios_tools, "sim") as sim,
        ):
            self.raises("APP_RUNNING", self.command, "defaults", "write", "item", "false")
            sim.assert_not_called()
            status.return_value = {"state": "stopped"}
            for value, args in (
                ("false", ("-bool", "NO")),
                ('"true"', ("-string", "true")),
                ("7", ("-int", "7")),
            ):
                self.command("defaults", "write", "item", value)
                sim.assert_called_with(*base, *args)
            self.command("defaults", "delete", "item")
            sim.assert_called_with("spawn", self.udid, "defaults", "delete", self.bundle, "item")

    def test_host_tools_refuse_reserved_domains_untrusted_values_and_frozen_tasks(self):
        with patch.object(ios_tools, "sim") as sim:
            for args in (
                ("notify", "post", "bad key"),
                ("notify", "get", "/other"),
                ("notify", "set", "alert", str(2**64)),
                ("notify", "post", "alert", "1"),
                ("defaults", "read", "../plist"),
                ("defaults", "delete", "x", "true"),
                ("defaults", "write", "key", "{}"),
                ("clipboard", "--text", "x" * 4097),
            ):
                self.raises("INVALID_ARGUMENT", self.command, *args)
            self.state["installed"]["bundleId"] = "com.apple.springboard"
            self.raises("INVALID_ARGUMENT", self.command, "notify", "post", "x")
            self.raises("INVALID_ARGUMENT", self.command, "defaults", "read", "key")
            self.state["task"] = "frozen"
            for args in (("notify", "get", "key"), ("defaults", "read", "key"), ("clipboard", "--text", "abc")):
                self.assertNotIn(args[0], contract.OPS)
                self.raises("TASK_ACTIVE", self.command, *args)
            sim.assert_not_called()

    def test_clipboard_never_accepts_a_host_or_reads_text(self):
        with patch.object(ios_tools, "sim") as sim:
            self.assertEqual(self.command("clipboard", "--text", "本地"), {"copied": True, "characters": 2})
            sim.assert_called_once_with("pbcopy", self.udid, stdin="本地".encode())

    def test_metrics_pin_process_and_reject_stale_series(self):
        schema = contract.OPS["app.metrics"].inputs
        for args in ({"samples": 21}, {"intervalMs": 0}, {"pid": 12}):
            self.raises("INVALID_ARGUMENT", contract.validate, args, schema)
        with (
            patch.object(runtime, "target", return_value=(100, "Relay")) as target,
            patch.object(runtime, "run", return_value=" 110.2 5001 Rs") as ps,
            patch.object(runtime.time, "sleep"),
        ):
            data = runtime.metrics(self.state, samples=2)
            self.assertEqual(len(data["samples"]), 2)
            self.assertEqual(data["peakRssBytes"], 5001 * 1024)
            self.assertEqual(data["samples"][0]["cpuPercent"], 110.2)
            self.assertEqual(ps.call_args.args[0], ["/bin/ps", "-p", 100, "-o", "%cpu=,rss=,state="])
            target.side_effect = [(100, "Relay"), Failure("TARGET_MISMATCH", "Replaced.")]
            self.raises("TARGET_MISMATCH", runtime.metrics, self.state)
