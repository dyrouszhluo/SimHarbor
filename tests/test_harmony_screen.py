"""The HarmonyOS capture uses only the selected display and actual JPEG timestamps."""

import base64
import io
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from simharbor import harmony_screen as screen
from simharbor import media_check
from simharbor.errors import Failure


class HarmonyScreenTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "native.mp4"
        self.device = Mock(hdc="/sdk/hdc", target="127.0.0.1:45601")
        self.device._command.side_effect = self.command

    @staticmethod
    def command(*args, **kwargs):
        if "mkdir " in args[1]:
            return "ready"
        if "snapshot_display" in args[1]:
            return "display 0, file type: jpeg, width: 1320, height: 2856"
        return ""

    def test_never_start_against_another_app_or_overwrite_a_file(self):
        with patch.object(screen.subprocess, "Popen") as popen:
            self.device._foreground.side_effect = Failure("APP_NOT_FOREGROUND", "Wrong app.")
            with self.assertRaises(Failure) as error:
                screen.HarmonyCapture(self.device, self.path, 5)
            self.assertEqual(error.exception.code, "APP_NOT_FOREGROUND")
            self.device._foreground.side_effect = None
            self.path.write_bytes(b"existing")
            for duration in (False, -1, 0, 28, "4", 1):
                with self.assertRaises(Failure):
                    screen.HarmonyCapture(self.device, self.path, duration)
            popen.assert_not_called()
            self.device._command.assert_not_called()
            self.assertEqual(self.path.read_bytes(), b"existing")

    def test_host_anchor_uses_shortest_device_clock_round_trip(self):
        stamps = ["1700000000.000000000", "1700000001.020000000", "1700000002.000000000"]
        with patch.object(screen, "run", side_effect=stamps) as run:
            with patch.object(screen.time, "monotonic", side_effect=[10, 10.8, 11, 11.04, 12, 12.1]):
                rtt, anchor = screen._clock(self.device)
        self.device.require_target.assert_called_once()
        self.assertAlmostEqual(rtt, 0.04)
        self.assertAlmostEqual(anchor, 10 - 1700000000)
        self.assertTrue(all(c.args[0][1:3] == ["-t", self.device.target] for c in run.call_args_list))

    def test_size_for_rotated_device_and_malformed_display(self):
        self.assertEqual(screen._size("width: 2856, height: 1320"), (952, 440))
        for message in ("permission denied", "width: 0, height: 0", "width: 100, height: 2"):
            with self.assertRaises(Failure):
                screen._size(message)

    def open_capture(self, stream=None):
        now = time.monotonic()
        self.first = now + 0.125
        if stream is None:
            frame = base64.b64encode(b"\xff\xd8content\xff\xd9")
            stream = b"1700000000.100000000 1700000000.150000000 " + frame + b"\nfinished\n"
        self.process = Mock(stdout=io.BytesIO(stream), returncode=0)
        with (
            patch.object(screen, "_clock", return_value=(0.01, now - 1700000000)),
            patch.object(screen, "_LANES", 1),
            patch.object(screen.subprocess, "Popen", return_value=self.process) as popen,
        ):
            capture = screen.HarmonyCapture(self.device, self.path, 4)
        self.assertEqual(popen.call_args.args[0][:4], ["/sdk/hdc", "-t", self.device.target, "shell"])
        self.assertIn("snapshot_display -w 440 -h 952", popen.call_args.args[0][-1])
        return capture

    def test_recording_uses_frame_midpoint_and_cleans_private_files_once(self):
        capture = self.open_capture()
        self.assertAlmostEqual(capture.begin, self.first, places=5)
        self.assertAlmostEqual(capture.first_epoch_ms, 1700000000125, places=2)
        self.assertEqual(capture.uncertainty_ms, 25)
        self.assertEqual(capture.method, "snapshot_display")
        self.assertEqual(capture.frames, [(capture.begin, b"\xff\xd8content\xff\xd9")])
        with patch.object(screen, "_encode") as encode:
            capture.stop()
            capture.stop()
            capture.cancel()
            encode.assert_called_once()
        self.process.wait.assert_called_once()
        self.assertEqual(capture.frames, [])
        self.assertIn("rmdir " + capture.remote, self.device._command.call_args.args[-1])

    def test_abort_does_not_encode_and_only_stops_owned_streams(self):
        capture = self.open_capture()
        self.process.wait.side_effect = [subprocess.TimeoutExpired("hdc", 1), 0]
        with patch.object(screen, "_encode") as encode:
            capture.cancel()
            capture.cancel()
            with self.assertRaises(Failure):
                capture.stop()
            encode.assert_not_called()
        self.process.kill.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_malformed_too_large_and_disconnected_streams_fail_closed(self):
        bad_frame = b"1700000000.100000000 1700000000.150000000 c2VjcmV0\n"
        for data in (b"secret\n", bad_frame, b"x" * (screen._FRAME_LIMIT + 1), b""):
            with self.assertRaises(Failure) as error:
                self.open_capture(data)
            self.assertEqual(error.exception.code, "CAPTURE_FAILED")
            self.assertNotIn("secret", str(error.exception.public()))
            self.assertIn("rmdir ", self.device._command.call_args.args[-1])
            self.assertFalse(self.path.exists())

    def test_foreground_loss_discards_pixels(self):
        capture = self.open_capture()
        self.device._foreground.side_effect = Failure("APP_NOT_FOREGROUND", "Changed.")
        with patch.object(screen, "_encode") as encode, self.assertRaises(Failure):
            capture.stop()
        encode.assert_not_called()
        self.assertEqual(capture.frames, [])

    @unittest.skipUnless(media_check.available(), "native video tools unavailable")
    def test_real_silent_h264_preserves_variable_frame_intervals(self):
        jpeg = screen.run(
            [
                media_check.tool("ffmpeg"),
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=teal:size=128x96",
                "-vframes",
                "1",
                "-c:v",
                "mjpeg",
                "-threads",
                "1",
                "-f",
                "image2pipe",
                "pipe:1",
            ],
            binary=True,
        )
        frames = [(t, jpeg) for t in (1, 0.97, 1.0001, 1.002, 1.305, 1.051, 1.187)]
        screen._encode(frames, 1, self.path)
        info = media_check.probe(self.path)
        self.assertEqual((info["video"], info["audio"]), ("h264", None))
        pts = screen.run(
            [
                media_check.tool("ffprobe"),
                "-v",
                "error",
                "-show_entries",
                "packet=pts_time",
                "-of",
                "csv=p=0",
                self.path,
            ]
        )
        self.assertEqual([round(1000 * float(t)) for t in pts.splitlines()], [0, 2, 51, 187, 305])
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
