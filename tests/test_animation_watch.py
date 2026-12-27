import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from simharbor import android_touchrig, animation, harmony_mcp, harmony_watch, watch_session
from simharbor.common import encode
from simharbor.errors import Failure
from vendor.touchrig.apploop.session_protocol import SessionError

KEY = "a" * 32
NAME = "lab-sheet"


def recording(key=KEY, values=(0, 0, -10, 20, 80, 160, 160), reason="stopped"):
    frames = []
    for i, y in enumerate(values):
        frames.append(
            {
                "t": 16 * i,
                "nodes": {NAME: [100, y, 20, 30, 1, 0]},
                "goals": {NAME: [100, 0 if i < 2 else 160, 20, 30, 1, 0]},
            }
        )
    return {"version": 1, "recordingId": key, "reason": reason, "targets": [NAME], "frames": frames}


def data(raw):
    return encode(raw).encode()


class Probe:
    def __init__(self):
        self.files = {}
        self.sent = []
        self.process = "one"
        self.corrupt = False

    def status(self):
        return {"connected": True, "processInstance": self.process}

    def send(self, name, path):
        params = json.loads(path.read_bytes())
        self.sent.append(params)
        key = params["recordingId"]
        finished = params["operation"] == "stop"
        if finished:
            self.files[f"simharbor-watch-{key}.json"] = data(recording(key))
        self.files["simharbor-watch-response.json"] = data(
            {
                "token": "invalid" if self.corrupt else params["token"],
                "recordingId": key,
                "state": "finished" if finished else "recording",
                "samples": 7 if finished else 0,
            }
        )

    def receive(self, name, path):
        path.write_bytes(self.files[name])

    def remove(self, *names):
        for name in names:
            self.files.pop(name, None)

    def exists(self, name, limit):
        return name in self.files


class WatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = animation.Recordings(self.root / "watch", "android")
        self.probe = Probe()

    def invoke(self, op, **params):
        return watch_session.execute(self.probe, self.store, op, params)

    def test_full_cycle_replay_status_and_offline_queries(self):
        request = {"targets": [NAME], "requestId": "c" * 32}
        start = self.invoke("start", **request)
        self.assertEqual(start, self.invoke("start", **request))
        self.assertEqual(len(self.probe.sent), 1)
        with self.assertRaises(Failure) as seen:
            self.invoke("stop", requestId=request["requestId"])
        self.assertEqual(seen.exception.code, "REQUEST_CONFLICT")
        self.assertEqual(self.invoke("status")["state"], "recording")
        with self.assertRaises(Failure) as busy:
            self.invoke("start")
        self.assertEqual(busy.exception.code, "WATCH_ACTIVE")
        reply = self.invoke("stop", requestId="d" * 32)
        self.assertEqual(reply, self.invoke("stop", requestId="d" * 32))
        self.assertEqual(reply["observations"][0]["type"], "wrongWay")
        self.assertEqual(len(self.probe.sent), 2)
        self.assertEqual(self.probe.files, {})
        self.probe = Mock()
        self.assertTrue(self.invoke("status")["retained"])
        self.assertEqual(self.invoke("list")["recordings"][0]["recordingId"], start["recordingId"])
        self.assertEqual(self.invoke("tree", atMs=35)["nodes"][0]["presentation"]["y"], -10)
        self.assertEqual(self.invoke("frames", node="#1", limit=2, after=2)["nextAfter"], 4)
        self.assertTrue(self.invoke("compare", nodes=[NAME, NAME])["aligned"])
        self.assertFalse(self.probe.mock_calls)

    def test_expired_collect_and_stale_instance(self):
        key = self.invoke("start")["recordingId"]
        self.probe.process = "two"
        self.assertEqual(self.invoke("status")["state"], "interrupted")
        with self.assertRaises(Failure) as interrupted:
            self.invoke("stop")
        self.assertEqual(interrupted.exception.code, "WATCH_INTERRUPTED")
        self.probe.files[f"simharbor-watch-{key}.json"] = data(recording(key, reason="duration"))
        self.assertFalse(self.invoke("status")["retained"])
        self.assertEqual(self.invoke("stop")["reason"], "duration")
        self.assertTrue(self.invoke("status")["retained"])
        self.assertEqual(len(self.probe.sent), 1)

    def test_unreadable_terminal_record_does_not_lock_out_next_recording(self):
        key = self.invoke("start")["recordingId"]
        self.probe.files[f"simharbor-watch-{key}.json"] = data({**recording(key), "frames": []})
        with self.assertRaises(Failure) as error:
            self.invoke("stop")
        self.assertEqual(error.exception.code, "MOTION_RECORDING_INVALID")
        self.assertNotEqual(self.invoke("start")["recordingId"], key)

    def test_unavailable_probe_and_stale_watch_do_not_wedge_start(self):
        with patch.object(self.probe, "send", side_effect=Failure("WATCH_UNAVAILABLE", "missing")):
            with self.assertRaises(Failure):
                self.invoke("start")
        key = self.invoke("start")["recordingId"]
        with patch.object(self.probe, "send", side_effect=Failure("WATCH_NOT_FOUND", "expired")):
            with self.assertRaises(Failure):
                self.invoke("stop")
        self.assertNotEqual(self.invoke("start")["recordingId"], key)

    def test_large_gap_and_zero_time_can_only_prove_observed_violations(self):
        for i, times in enumerate(([0, 0, 0, 0, 0, 15], [0, 10, 20, 3000, 3010, 3020])):
            for bad in (False, True):
                key = f"{i * 2 + bad:032x}"
                raw = recording(key, values=(0, 0, -10 if bad else 10, 80, 160, 160))
                for frame, t in zip(raw["frames"], times):
                    frame["t"] = t
                self.store.save(data(raw), key, [NAME])
                check = {"id": "direction", "type": "noReversal", "node": NAME, "channel": "y"}
                result = self.invoke("motion", recordingId=key, checks=[check])
                self.assertEqual(result["outcome"], "failed" if bad else "inconclusive")

    def test_lost_receipt_never_replays_write(self):
        self.probe.corrupt = True
        for _ in range(2):
            with self.assertRaises(Failure) as error:
                self.invoke("start", requestId="d" * 32)
            self.assertEqual(error.exception.details["written"], "unknown")
        self.assertEqual(len(self.probe.sent), 1)
        self.assertEqual(self.invoke("status")["state"], "pending")
        self.probe.corrupt = False
        self.assertEqual(self.invoke("stop")["state"], "finished")

    def test_rejects_malformed_data_and_links(self):
        for change in [
            {"targets": ["../bad"]},
            {"targets": [NAME, NAME]},
            {"frames": []},
            {"recordingId": "b" * 32},
            {"version": True},
            {"extra": "ignored?"},
            {"frames": [{"t": 1, "nodes": {NAME: [1, 2, 3, 4, 1, 0]}}, {"t": 0, "nodes": {}}]},
            {"frames": [{"t": 0, "nodes": {"unregistered": [0, 0, 30, 20, 1, 0]}}]},
            {"frames": [{"t": 0, "nodes": {NAME: [True, 2, 3, 4, 1, 0]}}]},
        ]:
            with self.subTest(change=change), self.assertRaises(Failure):
                self.store.save(data({**recording(), **change}), KEY, [NAME])
        with self.assertRaises(Failure):
            self.store.save(data(recording()), KEY, ["different"])
        (self.store.folder / (KEY + ".json")).symlink_to(self.root / "outside")
        with self.assertRaises((SessionError, OSError)):
            self.store.load(KEY)
        with self.assertRaises(Failure):
            self.store.load("../outside")

    def test_verdict_direction_missing_goal_sampling_and_rotation(self):
        specs = [
            {"id": "direction", "type": "noReversal", "node": NAME, "channel": "y"},
            {"id": "display", "type": "smooth", "node": NAME, "maxMissed": 0},
        ]
        cases = [
            ("bad", "failed"),
            ("good", "passed"),
            ("unknown", "inconclusive"),
            ("gap", "inconclusive"),
            ("limited", "inconclusive"),
        ]
        for i, (case, expected) in enumerate(cases):
            key = f"{i:032x}"
            raw = recording(key, values=(0, 0, -5 if case == "bad" else 5, 80, 160, 160))
            if case == "gap":
                raw["frames"][2]["missed"] = 2
            if case == "limited":
                raw["reason"] = "limit"
            if case == "unknown":
                for f in raw["frames"]:
                    f.pop("goals")
            self.store.save(data(raw), key, [NAME])
            result = self.invoke("motion", recordingId=key, checks=specs)
            self.assertEqual([c["outcome"] for c in result["checks"]], [expected, "inconclusive"])
        raw = recording()
        for i, deg in enumerate([179, -179]):
            raw["frames"][i]["nodes"][NAME][5] = deg
        self.store.save(data(raw), KEY, [NAME])
        self.assertEqual(
            self.invoke("frames", node=NAME, recordingId=KEY)["frames"][1]["presentation"]["rotation"], 181
        )

    def test_mcp_opt_in_and_input_validation(self):
        device = Mock(
            target="TEST",
            bundle="test.app",
            state={"touchrig": True, "package": "test.app"},
            serial="emulator-5680",
            base=self.root,
        )
        self.assertNotIn("harmony_touchrig_watch_start", harmony_mcp.Session(device).tools)
        read = harmony_mcp.Session(device, read_only=True, touchrig=True)
        self.assertIn("harmony_touchrig_watch_report", read.tools)
        self.assertNotIn("harmony_touchrig_watch_start", read.tools)
        self.assertNotIn("harmony_touchrig_watch_animate", read.tools)
        with self.assertRaises(Failure):
            harmony_watch.execute(device, "watch.start", {})
        with self.assertRaises(Failure):
            android_touchrig.execute(device, "watch.start", {})
        for action, params in (
            ("watch.start", {"targets": ["a", "a"]}),
            ("watch.start", {"targets": ["../outside"]}),
            ("watch.stop", {"recordingId": "../file"}),
            ("watch.compare", {"nodes": ["a"]}),
            ("watch.start", {"durationMs": True}),
            ("watch.report", {"path": "/"}),
        ):
            with self.assertRaises(Failure):
                android_touchrig.execute(device, action, params, allow_writes=True)
            with (
                patch("simharbor.harmony_watch.directory", return_value=self.root / "harmony"),
                self.assertRaises(Failure),
            ):
                harmony_watch.execute(device, action, params, allow_writes=True)
        self.assertFalse(device.mock_calls)

    def test_harmony_uses_same_checks_and_receipts(self):
        device = Mock(target="TEST", bundle="test.app")
        with (
            patch("simharbor.harmony_watch.directory", return_value=self.root / "harmony"),
            patch("simharbor.harmony_watch.HarmonyProbe", return_value=self.probe),
        ):
            session = harmony_mcp.Session(device, touchrig=True)
            with patch("simharbor.common.home", return_value=self.root):
                for op, params in (
                    ("start", {"targets": [NAME]}),
                    ("animate", {"scene": "sheet-wrong-way"}),
                    ("stop", {}),
                ):
                    result = session.invoke("harmony_touchrig_watch_" + op, params)["structuredContent"]
                    self.assertEqual(result["unit"], "vp")
            self.assertEqual(result["observations"][0]["firstDelta"], -10)
