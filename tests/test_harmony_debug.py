import base64
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from simharbor import harmony_debug as debug
from simharbor import harmony_points as points
from simharbor.errors import Failure


def packet(**message):
    data = json.dumps(message).encode()
    size = len(data)
    return b"\x81" + (bytes([size]) if size < 126 else b"\x7e" + size.to_bytes(2, "big")) + data


def ack(number):
    return packet(id=number, result={})


def paused(line, reason="Break on start"):
    frame = {
        "functionName": "Entry.func_main_0(private)",
        "location": {"lineNumber": line},
        "url": "/private/entry/src/main/ets/EntryAbility.ts",
        "scopeChain": [{"type": "local", "object": {"objectId": "42", "description": "private"}}],
    }
    return packet(method="Debugger.paused", params={"reason": reason, "callFrames": [frame]})


START = ack(1) + ack(2) + ack(3)
RESUMED = packet(method="Debugger.resumed", params={})
STOP = START + paused(-1) + RESUMED + ack(4) + paused(2, "other")
LOCALS = packet(id=5, result={"result": [{"name": "token", "value": "private"}]})
END = RESUMED + ack(6) + ack(7)
URL = "entry|entry|1.0.0|src/main/ets/editor/Project.ts"
POINT = points.Point(URL, 84, 100)


class MappingTests(unittest.TestCase):
    def test_unique_mapping_belongs_to_the_approved_hap(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / points.SOURCE
            source.parent.mkdir(parents=True)
            source.write_text("offline\nthis.clips.splice(this.selected, 1, new Clip(")
            hap = Path(temp) / "app.hap"
            mapping = {"version": 3, "sources": [points.SOURCE], "mappings": "AAAA;;AACA"}
            with zipfile.ZipFile(hap, "w") as f:
                f.writestr("ets/sourceMaps.map", json.dumps({URL: mapping}))
            approved = hashlib.sha256(hap.read_bytes()).hexdigest()
            self.assertEqual(points.split_point(Path(temp), hap, approved), points.Point(URL, 2, 2))
            with self.assertRaises(Failure):
                points.split_point(Path(temp), hap, "a" * 64)
            source.write_text(source.read_text() * 2)
            with self.assertRaises(Failure):
                points.split_point(Path(temp), hap, approved)

    def test_bad_and_ambiguous_vlq_maps(self):
        for text in ("", "AAAA", "AACA;AAAA", "AA_", "g", "g" * 30, "ACAA", "AAA", "AAFA"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                points._generated({"version": 3, "sources": [points.SOURCE], "mappings": text}, 2)


class ArkTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.connection.__enter__.return_value = self.connection
        patcher = patch.object(debug.socket, "create_connection", return_value=self.connection)
        self.connect = patcher.start()
        self.addCleanup(patcher.stop)
        self.methods = []
        self.connection.sendall.side_effect = self.receive
        self.device = Mock(bundle="dev.harbor.app", target="test-device")
        self.device._active.return_value = [self.device.bundle]
        self.device._command.side_effect = self.command
        self.pid = self.mapping = ""
        self.registration = iter(["1987", "987"])
        self.messages = STOP + LOCALS + END

    def command(self, *args, timeout):
        self.assertLessEqual(timeout, 10)
        if args == ("shell", "pidof", self.device.bundle):
            return self.pid
        if args == ("shell", "aa", "start", "-b", self.device.bundle, "-a", "EntryAbility", "-D"):
            self.pid = "987"
            return "start ability successfully."
        if args == ("jpid",):
            return next(self.registration)
        if args == ("fport", "ls"):
            return self.mapping
        if args[:2] == ("fport", "rm"):
            self.assertEqual(self.mapping, f"test-device {args[2]} {args[3]} [Forward]")
            self.mapping = ""
            return "OK"
        self.assertEqual(args, ("fport", args[1], "ark:987@Debugger"))
        self.assertRegex(args[1], r"^tcp:[1-9][0-9]{3,4}$")
        self.mapping = f"test-device {args[1]} {args[2]} [Forward]"
        return "Forwardport result:OK"

    def receive(self, data):
        if data.startswith(b"GET "):
            self.assertIn(b"\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n", data)
            key = data.split(b"Sec-WebSocket-Key: ")[1].split(b"\r")[0]
            digest = hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
            header = (
                b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
                b"Sec-WebSocket-Accept: " + base64.b64encode(digest) + b"\r\n\r\n"
            )
            stream = header + self.messages
            self.connection.recv.side_effect = [stream[:19], stream[19:-3], stream[-3:], b""]
            return
        offset = 2
        if data[1] == 0xFE:
            self.assertEqual(int.from_bytes(data[2:4], "big"), len(data) - 8)
            offset = 4
        else:
            self.assertEqual(data[:2], bytes([0x81, 0x80 | (len(data) - 6)]))
        message = json.loads(bytes(b ^ data[offset + i % 4] for i, b in enumerate(data[offset + 4 :])))
        self.methods.append(message["method"])

    def breakpoint_packets(self, *, actual=84, script="2", hit=84, late_script=False, prefix=b"", suffix=b""):
        parsed = packet(method="Debugger.scriptParsed", params={"url": URL, "scriptId": "2"})
        bound = packet(
            id=3,
            result={
                "breakpointId": f"id:84:0:{URL}",
                "locations": [{"scriptId": "2", "lineNumber": 84, "columnNumber": 0}],
            },
        )
        frame = {
            "functionName": "split",
            "url": URL,
            "location": {"scriptId": script, "lineNumber": actual, "columnNumber": 8},
            "scopeChain": [{"type": "local", "object": {"objectId": "18"}}],
        }
        event = packet(
            method="Debugger.paused",
            params={"reason": "other", "callFrames": [frame], "hitBreakpoints": [f"id:{hit}:8:{URL}"]},
        )
        enabled = ack(2) + parsed if late_script else parsed + ack(2)
        return (
            ack(1)
            + enabled
            + bound
            + prefix
            + event
            + suffix
            + LOCALS
            + ack(8)
            + RESUMED
            + ack(9)
            + RESUMED
            + ack(10)
        )

    @staticmethod
    def startup(reason="Break on start", name="Index", line=-1, hits=None):
        frame = {
            "functionName": "",
            "url": URL.replace("editor/Project.ts", f"pages/{name}.ts"),
            "location": {"scriptId": "1", "lineNumber": line, "columnNumber": 0},
        }
        return packet(
            method="Debugger.paused",
            params={"reason": reason, "callFrames": [frame], "hitBreakpoints": hits or []},
        )

    def test_one_startup_pause_may_precede_the_real_mapped_split(self):
        for before, after in ((RESUMED + ack(11), b""), (ack(11) + RESUMED, b""), (RESUMED, ack(11))):
            with self.subTest(before=before):
                self.pid = "987"
                self.registration = iter([self.pid])
                self.messages = self.breakpoint_packets(prefix=self.startup() + before, suffix=after)
                self.device.interact.reset_mock()
                self.methods.clear()
                result = debug.split(self.device, self.pid, POINT)
                self.assertEqual(result["frames"][0], {"name": "split", "file": "Project.ets", "line": 100})
                self.assertEqual(self.methods.count("Debugger.resume"), 2)
                self.device.interact.assert_called_once()
                self.assertFalse(self.mapping)

    def test_synthetic_stop_must_be_unique_expected_and_actually_resume(self):
        for prefix in (
            self.startup(reason="other") + RESUMED + ack(11),
            self.startup(name="Other") + RESUMED + ack(11),
            self.startup(line=1) + RESUMED + ack(11),
            self.startup(hits=["unexpected"]) + RESUMED + ack(11),
            self.startup() + ack(11),
            self.startup() + RESUMED + ack(11) + self.startup(),
        ):
            with self.subTest(prefix=prefix):
                self.pid = "987"
                self.registration = iter([self.pid])
                self.messages = self.breakpoint_packets(prefix=prefix)
                self.device.interact.reset_mock()
                with self.assertRaises(Failure):
                    debug.split(self.device, self.pid, POINT)
                self.device.interact.assert_called_once()
                self.assertFalse(self.mapping)

    def test_split_waits_for_the_expected_script_after_enable_ack(self):
        self.pid = "987"
        self.registration = iter([self.pid])
        self.messages = self.breakpoint_packets(late_script=True)
        report = debug.split(self.device, self.pid, POINT)
        self.assertTrue(report["detached"])
        self.assertFalse(self.mapping)
        self.device.interact.assert_called_once()

    def test_unconfirmed_script_never_sends_a_tap_and_reports_the_operation(self):
        self.pid = "987"
        self.registration = iter([self.pid])
        self.messages = ack(1) + ack(2)
        with self.assertRaises(Failure) as caught:
            debug.split(self.device, self.pid, POINT)
        self.assertEqual(caught.exception.details, {"debugAction": "script"})
        self.assertFalse(self.mapping)
        self.device.interact.assert_not_called()

    def test_split_uses_the_mapping_and_only_one_ui_input(self):
        self.pid = "987"
        self.registration = iter([self.pid])
        self.messages = self.breakpoint_packets()
        result = debug.split(self.device, self.pid, POINT)
        self.assertEqual(result["frames"], [{"name": "split", "file": "Project.ets", "line": 100}])
        self.assertEqual(result["variables"], 1)
        self.assertNotIn("private", str(result))
        self.device.interact.assert_called_once_with("ui.tap", {"target": "tool_split"})
        self.assertFalse(self.mapping)
        self.assertEqual(self.methods[-3:], ["Debugger.removeBreakpoint", "Debugger.resume", "Debugger.disable"])

    def test_split_trigger_failure_preserves_only_the_code(self):
        self.pid = "987"
        self.registration = iter([self.pid])
        self.messages = self.breakpoint_packets()
        self.device.interact.side_effect = Failure("TARGET_NOT_UNIQUE", "private")
        with self.assertRaises(Failure) as caught:
            debug.split(self.device, self.pid, POINT)
        self.assertEqual(caught.exception.code, "TARGET_NOT_UNIQUE")
        self.assertEqual(caught.exception.details, {"debugAction": "trigger"})
        self.assertNotIn("private", str(caught.exception.public()))
        self.assertFalse(self.mapping)
        self.device.interact.assert_called_once()

    def test_foreign_pause_is_never_a_split(self):
        for changed in ({"actual": 85}, {"script": "3"}, {"hit": 83}):
            with self.subTest(**changed):
                self.pid = "987"
                self.registration = iter([self.pid])
                self.messages = self.breakpoint_packets(**changed)
                self.device.interact.reset_mock()
                with self.assertRaises(Failure):
                    debug.split(self.device, self.pid, POINT)
                self.device.interact.assert_called_once()
                self.assertEqual(self.methods[-2:], ["Debugger.resume", "Debugger.disable"])
                self.assertFalse(self.mapping)

    @patch("simharbor.harmony_debug.time.sleep")
    def test_entry_step_variable_count_and_confirmed_detach(self, sleep):
        result = debug.launch(self.device)
        self.assertEqual(
            result,
            {
                "backend": "ark-cdp",
                "state": "stopped",
                "threads": 1,
                "frames": [{"name": "func_main_0", "file": "EntryAbility.ts", "line": 3}],
                "variables": 1,
                "resumed": True,
                "detached": True,
                "forwardRemoved": True,
            },
        )
        self.assertEqual(
            self.methods,
            [
                "Runtime.enable",
                "Debugger.enable",
                "Runtime.runIfWaitingForDebugger",
                "Debugger.stepInto",
                "Runtime.getProperties",
                "Debugger.resume",
                "Debugger.disable",
            ],
        )
        sleep.assert_called_once()  # PID 1987 is not the app's PID 987.
        self.assertFalse(self.mapping)
        self.device.stop.assert_not_called()

    def test_no_debugger_for_invalid_ability_or_running_target(self):
        with self.assertRaises(Failure):
            debug.launch(self.device, "Bad;input")
        self.device._command.assert_not_called()
        self.pid = "111"
        with self.assertRaises(Failure):
            debug.launch(self.device)
        self.connect.assert_not_called()
        self.device.stop.assert_not_called()

    def test_forward_timeout_cleans_only_observed_mapping_without_retrying_writes(self):
        def slow_ack(*args, timeout):
            self.assertEqual(timeout, 10)
            result = self.command(*args, timeout=timeout)
            if args[0] == "fport" and args[1].startswith("tcp:"):
                raise Failure("TIMEOUT", "HDC did not acknowledge the forward", 3)
            return result

        self.device._command.side_effect = slow_ack
        with self.assertRaises(Failure) as caught:
            debug.launch(self.device)
        self.assertEqual(caught.exception.code, "TIMEOUT")
        calls = [c.args for c in self.device._command.call_args_list]
        self.assertEqual(sum(a[0] == "fport" and a[1].startswith("tcp:") for a in calls), 1)
        self.assertEqual(sum(a[:2] == ("fport", "rm") for a in calls), 1)
        self.assertEqual(sum(a[:3] == ("shell", "aa", "start") for a in calls), 1)
        self.assertFalse(self.mapping)
        self.connect.assert_not_called()
        self.device.stop.assert_called_once()

    def test_failed_observation_releases_app_and_mapping_and_drops_diagnostics(self):
        self.messages = STOP + packet(id=5, error={"message": "private"})
        with self.assertRaises(Failure) as caught:
            debug.launch(self.device)
        self.assertNotIn("private", str(caught.exception.public()))
        self.assertEqual(self.methods[-2:], ["Debugger.resume", "Debugger.disable"])
        self.assertFalse(self.mapping)
        self.device.stop.assert_called_once()

    def test_reject_spurious_stop_bad_wire_data_or_unconfirmed_release(self):
        for data in (
            START + paused(2, "exception"),
            b"\x81\x7f" + (1 << 22).to_bytes(8, "big"),
            b"\x81\x03bad",
            STOP + LOCALS + RESUMED + ack(6),
            STOP + LOCALS + ack(6) + ack(7),
            STOP + LOCALS + RESUMED + ack(6) + paused(6) + ack(7),
        ):
            self.messages = data
            with self.assertRaises(Failure):
                debug._inspect(12345)

    def test_leave_rebound_mapping_and_restarted_app_alone(self):
        def replaced(port):
            self.pid = "432"
            self.mapping = f"test-device tcp:{port} ark:432@Debugger [Forward]"
            raise Failure("DEBUG_TIMEOUT", "timeout")

        with patch.object(debug, "_inspect", replaced), self.assertRaises(Failure):
            debug.launch(self.device)
        self.assertIn("ark:432", self.mapping)
        self.device.stop.assert_not_called()
