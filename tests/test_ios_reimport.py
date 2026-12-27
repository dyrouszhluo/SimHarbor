"""Exercise the Photos round trip without a simulator or an external decoder."""

import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from examples.Cutleaf.tools import ios_edits
from simharbor import media_check
from simharbor.common import parse_json
from simharbor.errors import Failure


def frames(*, reverse=False, flipped=False, frozen=False):
    """A brightening colour panel beside a static dark one, in decoded RGB24."""
    dark = bytes([32, 60, 80]) * (media_check.PIXELS // 2)
    samples = []
    for n in range(media_check.SAMPLES):
        delta = 0 if frozen else 2 * n
        light = bytes([180 + delta, 200 + delta, 100]) * (media_check.PIXELS // 2)
        samples.append(light + dark if flipped else dark + light)
    return b"".join(reversed(samples) if reverse else samples)


class PhotosReimportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.movie = self.folder / "android.mp4"
        self.movie.write_bytes(b"portrait")
        self.rendered = self.folder / "roundtrip.mp4"
        self.readback = self.folder / "reimported.mp4"
        self.report = self.folder / "reimported.json"
        self.box = Mock()
        self.box.state.return_value = {
            "installed": {"bundleId": ios_edits.BUNDLE},
            "device": "Test",
            "runtime": "iOS",
        }
        tile = {"id": ios_edits.TILE, "role": "Image", "frame": [10, 10, 20, 20]}
        self.grid = {
            "screen": [0, 0, 100, 200],
            "truncated": False,
            "nodes": [{**tile, "label": "original"}, {**tile, "label": "new", "frame": [40, 10, 20, 20]}],
        }
        self.box.call.side_effect = lambda op, args=None: {
            "device.privacy": {"appState": "stopped"},
            "screenshot": {"path": self.movie},
            "ui.tree": self.grid,
        }.get(op)
        self.old = (10, 123, 100)
        new = (11, 123, 100)
        self.stamps = [None, self.old, self.old, self.old, new, new]
        self.pull = Mock(
            side_effect=lambda box, name, path: {"sha256": "new" if path == self.readback else "old"}
        )
        self.saved = 23.5
        self.source_duration = 11.75
        self.timeline = None
        self.readback_timeline = None
        self.estimate = None
        self.actual = {}
        self.decoded = frames()

    def exercise(self):
        # Supply actual ISO BMFF clocks. The host still gets the independent
        # sample and format duration that each version of ffprobe would see.
        def atom(name, body):
            return struct.pack(">I4s", len(body) + 8, name) + body

        def headers(seconds):
            ticks = round(seconds * 600)
            movie = atom(b"mvhd", bytes(12) + struct.pack(">II", 600, ticks))
            track = atom(b"tkhd", bytes(20) + struct.pack(">I", ticks))
            edit = atom(b"elst", struct.pack(">IIIiI", 0, 1, ticks, 20, 65536))
            return atom(b"moov", movie + atom(b"trak", track + atom(b"edts", edit)))

        self.rendered.write_bytes(headers(self.timeline or self.saved))
        self.readback.write_bytes(
            headers(self.readback_timeline or self.timeline or self.actual.get("duration", self.saved))
        )

        def probe(path):
            duration = self.source_duration if path == self.movie else self.saved
            return {
                "video": "h264",
                "videoStart": 0,
                "audio": None,
                "duration": duration,
                "containerDuration": duration if path == self.movie else self.estimate or duration,
                "width": 720,
                "height": 1280 if path == self.movie else 900,
                **(self.actual if path == self.readback else {}),
            }

        def decode(path, duration, **kwargs):
            return self.decoded if path == self.readback else frames()

        with (
            patch.object(ios_edits.host, "media"),
            patch.object(ios_edits, "picker", side_effect=[{"nodes": self.grid["nodes"][:1]}, self.grid]),
            patch.object(ios_edits, "ios_stamp", side_effect=self.stamps),
            patch.object(ios_edits.delivery, "pull", self.pull),
            patch.object(media_check, "probe", side_effect=probe),
            patch.object(media_check, "frames", side_effect=decode) as samples,
        ):
            result = ios_edits.exercise(self.box, self.movie, self.folder, self.source_duration)
        samples.assert_called_with(self.rendered, self.saved, crop=(4, 5), start=0)
        return result

    def test_new_export_at_normal_speed_is_compared_to_the_saved_ios_movie(self):
        result = self.exercise()
        self.assertTrue(result["passed"])
        self.assertEqual(result["outputSHA256"], "old")
        self.pull.assert_called_with(self.box, ios_edits.MOVIE, self.readback)
        self.box.call.assert_any_call("runtime.wait", {"where": {"storage.exports": 2}})
        report = parse_json(self.report.read_bytes())
        self.assertTrue(report["passed"])
        self.assertEqual(
            result["reimport"],
            {
                "durationMs": 23500,
                "presentationDuration": 23.5,
                "speedPercent": 100,
                "parts": 1,
                "sha256": "new",
                "checks": report["checks"],
                "media": report["media"],
            },
        )

    def test_photos_tracks_the_edit_while_the_decoder_checks_the_samples(self):
        self.timeline = 14120 / 600
        self.source_duration = 353 / 30
        for self.estimate in (23.533333, 23.5):
            with self.subTest(format_duration=self.estimate):
                self.box.call.reset_mock()
                result = self.exercise()
                self.assertEqual(result["reimport"]["media"]["duration"], 23.5)
                self.assertEqual(result["reimport"]["durationMs"], 23533)
                self.assertEqual(result["reimport"]["presentationDuration"], self.timeline)
                self.assertTrue(result["reimport"]["checks"]["presentation"])
                self.box.call.assert_any_call(
                    "ui.wait", {"target": "time.duration", "timeoutMs": 30000, "label": "00:23.53"}
                )
                self.box.call.assert_any_call(
                    "runtime.wait",
                    {
                        "where": {"storage.parts": 1, "storage.durationMs": 23533, "storage.speedPercent": 100},
                        "timeoutMs": 15000,
                    },
                )

    def test_wrong_readback_edit_leaves_a_failed_receipt_even_if_ffprobe_matches(self):
        self.timeline = 14120 / 600
        self.source_duration = 353 / 30
        self.readback_timeline = 23.5
        with self.assertRaises(Failure) as exc:
            self.exercise()
        self.assertEqual(exc.exception.code, "MEDIA_MISMATCH")
        report = parse_json(self.report.read_bytes())
        self.assertFalse(report["passed"])
        self.assertFalse(report["checks"]["presentation"])
        self.assertTrue(report["checks"]["duration"])
        self.assertEqual(report["clockError"]["presentationDuration"], 23.5)
        self.assertEqual(exc.exception.details, report)

    def test_stale_or_missing_document_never_reaches_decoder(self):
        for prefix in ([], [None, self.old, self.old]):
            for current in (None, self.old):
                self.stamps = [*prefix, self.old, current]
                with self.subTest(stamps=self.stamps), self.assertRaises(Failure) as exc:
                    self.exercise()
                self.assertEqual(exc.exception.code, "STALE_MOVIE")
                destination = self.readback if prefix else self.rendered
                self.assertNotIn(call(self.box, ios_edits.MOVIE, destination), self.pull.call_args_list)
                self.assertFalse(self.report.exists())

    def test_lost_document_before_reexport_cannot_be_hidden_by_a_successful_export(self):
        self.stamps = [None, self.old, self.old, None]
        with self.assertRaises(Failure) as exc:
            self.exercise()
        self.assertEqual(exc.exception.code, "EXPORT_CHANGED")
        self.assertFalse(self.report.exists())

    def test_replacement_during_pull_invalidates_readback(self):
        self.stamps[-1] = self.old
        with self.assertRaises(Failure) as exc:
            self.exercise()
        self.assertEqual(exc.exception.code, "DOCUMENT_CHANGED")
        self.assertFalse(self.report.exists())

    def test_partial_frame_is_measured_from_the_saved_movie(self):
        self.saved = 23.483333
        self.actual = {"duration": 23.5, "containerDuration": 23.5}
        self.assertEqual(self.exercise()["reimport"]["durationMs"], 23483)
        self.actual = {"duration": 23.533333, "containerDuration": 23.533333}
        with self.assertRaises(Failure) as exc:
            self.exercise()
        self.assertEqual(exc.exception.code, "MEDIA_MISMATCH")
        self.assertFalse(exc.exception.details["checks"]["duration"])

    def test_media_mismatches_leave_failed_evidence(self):
        for check, metadata, pixels in (
            ("duration", {"duration": 23.466667}, frames()),
            ("duration", {"containerDuration": 23.533333}, frames()),
            ("composition", {}, frames(flipped=True)),
            ("motion", {}, frames(frozen=True)),
            ("motionTiming", {}, frames(reverse=True)),
            ("silent", {"audio": "aac"}, frames()),
            ("ratio", {"height": 1280}, frames()),
        ):
            with self.subTest(check=check, metadata=metadata):
                self.actual, self.decoded = metadata, pixels
                with self.assertRaises(Failure) as exc:
                    self.exercise()
                self.assertEqual(exc.exception.code, "MEDIA_MISMATCH")
                report = parse_json(self.report.read_bytes())
                self.assertFalse(report["passed"])
                self.assertFalse(report["checks"][check])
                self.assertEqual(exc.exception.details, report)
