"""Exercise the handoff between asynchronous device writers and offline v2 queries."""

import itertools
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from simharbor import animation, watch_session
from simharbor.errors import Failure
from tests.test_animation_watch import NAME, Probe, data

REGION = [0, 0, 1, 0.5]


class DeferredProbe(Probe):
    def send(self, name, path):
        super().send(name, path)
        request = self.sent[-1]
        if request["operation"] == "stop":
            output = f"simharbor-watch-{request['recordingId']}.json"
            del self.files[output]
            self.files[output + ".tmp"] = b'{"version":2,'


class DeviceHandoffTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = animation.Recordings(Path(folder.name) / "watch", "android")
        self.probe = DeferredProbe()
        self.key = self.invoke("start", targets=[NAME], region=REGION)["recordingId"]
        self.path = f"simharbor-watch-{self.key}.json"

    def invoke(self, op, **params):
        return watch_session.execute(self.probe, self.store, op, params)

    def publish(self, region):
        initial = [30, 30, 10, 10, 1, 179]
        self.probe.files.pop(self.path + ".tmp", None)
        self.probe.files[self.path] = data(
            {
                "version": 2,
                "recordingId": self.key,
                "region": region,
                "targets": [NAME],
                "reason": "background",
                "frames": [
                    {"i": 0, "t": 0, "full": True, "nodes": {NAME: initial}, "goals": {NAME: initial}},
                    {"i": 1, "t": 16, "remove": [NAME]},
                    {"i": 2, "t": 32, "nodes": {NAME: [30, 30, 10, 10, 1, -179]}},
                ],
            }
        )

    def test_late_publish_survives_process_change_and_reentry_resets_rotation(self):
        with patch.object(watch_session, "time") as clock, self.assertRaises(Failure) as pending:
            clock.monotonic.side_effect = itertools.count(step=4)
            self.invoke("stop", recordingId=self.key)
        self.assertEqual(pending.exception.code, "WATCH_PENDING")
        self.assertEqual(self.store.ids(), [])
        self.publish(REGION)
        self.probe.process = "two"
        record = self.invoke("stop", recordingId=self.key)
        self.assertEqual(record["region"], REGION)
        self.assertEqual([req["operation"] for req in self.probe.sent], ["start", "stop"])
        self.assertEqual(self.invoke("tree", atMs=16)["nodes"], [])
        node = self.invoke("tree", atMs=32)["nodes"][0]
        self.assertIsNone(node["model"])
        self.assertEqual(node["presentation"]["rotation"], -179)

    def test_wrong_region_is_retained_for_diagnosis_without_blocking_next_start(self):
        self.publish([0, 0, 1, 1])
        with self.assertRaises(Failure) as invalid:
            self.invoke("stop", recordingId=self.key)
        self.assertEqual(invalid.exception.code, "MOTION_RECORDING_INVALID")
        self.assertIn(self.path, self.probe.files)
        self.assertEqual(self.store.ids(), [])
        self.assertNotEqual(self.invoke("start", targets=[NAME])["recordingId"], self.key)

    def pending_stop(self):
        request_id = "f" * 32
        with patch.object(watch_session, "time") as clock:
            clock.monotonic.side_effect = itertools.count(step=4)
            for _ in range(2):
                with self.assertRaises(Failure) as pending:
                    self.invoke("stop", requestId=request_id)
                self.assertEqual(pending.exception.code, "WATCH_PENDING")
                self.assertEqual(pending.exception.details["recordingId"], self.key)
        self.assertEqual([req["operation"] for req in self.probe.sent], ["start", "stop"])
        return request_id

    def test_retry_pending_receipt_collects_published_file_once(self):
        request_id = self.pending_stop()
        self.publish(REGION)
        report = self.invoke("stop", requestId=request_id)
        self.assertEqual(report["recordingId"], self.key)
        self.assertEqual(report["requestId"], request_id)
        self.assertEqual(report, self.invoke("stop", requestId=request_id))
        self.assertNotIn(self.path, self.probe.files)
        self.assertEqual(len(self.probe.sent), 2)

    def test_pending_receipt_cannot_stop_a_new_recording(self):
        request_id = self.pending_stop()
        self.publish(REGION)
        new = self.invoke("start", targets=[NAME])
        self.assertNotEqual(new["recordingId"], self.key)
        report = self.invoke("stop", requestId=request_id)
        self.assertEqual(report["recordingId"], self.key)
        self.assertEqual(report, self.invoke("stop", requestId=request_id))
        status = self.invoke("status")
        self.assertEqual(status["recordingId"], new["recordingId"])
        self.assertEqual(status["state"], "recording")
        self.assertEqual([req["operation"] for req in self.probe.sent], ["start", "stop", "start"])
