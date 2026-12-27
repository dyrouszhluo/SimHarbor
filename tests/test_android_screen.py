"""Lifecycle and timing checks without access to adb or any system device."""

import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from simharbor.android_screen import AndroidCapture, _first_uptime
from simharbor.errors import Failure

LEGACY = b"#VV1NSC0PET1ME!#" + struct.pack("<IQ", 1, 1234567)
CURRENT = b"#VV1NSC0PET1ME2#" + struct.pack("<IQIQ", 2, 1000, 1, 1234567123)


class Emulator:
    state = {"package": "dev.app.cutleaf"}

    def __init__(self):
        self.pid = "427"
        self.mp4 = b"....ftyp....mdat" + LEGACY + CURRENT + b"moov"
        self.commands = []
        self.finished = threading.Event()
        self.started = threading.Event()

    def adb(self, operation, program, **kwargs):
        self.command_line = program.split("exec ")[1]
        self.started.set()
        self.finished.wait(3)
        return ""

    def command(self, *args, **kwargs):
        self.commands.append(args)
        if args[0] == "exec-out":
            return self.mp4
        if args[1].startswith("for i"):
            self.started.wait(3)
            return self.pid
        if args[1] == "cat":
            return self.pid
        if "kill -2 " in args[1]:
            self.finished.set()


class AndroidScreenTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.file = Path(work.name) / "capture.mp4"
        self.device = Emulator()
        self.addCleanup(self.device.finished.set)
        foreground = patch("simharbor.android.foreground", return_value=self.device.state["package"])
        self.foreground = foreground.start()
        self.addCleanup(foreground.stop)
        size = patch("simharbor.android.dimensions", return_value=(1080, 2340))
        size.start()
        self.addCleanup(size.stop)

    def test_timing_tracks_and_legacy_fallback(self):
        self.assertAlmostEqual(_first_uptime(CURRENT), 1234.567123)
        self.assertAlmostEqual(_first_uptime(LEGACY), 1234.567)
        self.assertAlmostEqual(_first_uptime(LEGACY + CURRENT[:-1]), 1234.567)
        for sample in [b"", LEGACY[:-1], CURRENT[:-1], CURRENT[:16] + struct.pack("<I", 4) + CURRENT[20:]]:
            self.assertIsNone(_first_uptime(sample))

    def test_rgb_requires_dedicated_display_and_bounded_lossless_transport(self):
        with self.assertRaises(Failure):
            AndroidCapture(self.device, self.file, 5, rgb=True)
        self.assertFalse(self.device.started.is_set())
        with patch("simharbor.android.dimensions", return_value=(412, 892)):
            with self.assertRaises(Failure):
                AndroidCapture(self.device, self.file, 6, rgb=True)
            self.device.mp4 = b"\x1f\x8bpacked"
            rec = AndroidCapture(self.device, self.file, 5, rgb=True)
            rec.stop()
        self.assertEqual(self.file.read_bytes(), self.device.mp4)
        self.assertIn("--size 412x892 --output-format=frames --time-limit 5", self.device.command_line)
        fetch = [a for a in self.device.commands if a[0] == "exec-out"]
        self.assertEqual(len(fetch), 1)
        self.assertIn(" | gzip -1 | head -c ", fetch[0][1])
        self.assertIsNone(rec.first_uptime_ms)

    def test_interrupt_is_limited_to_the_exact_encoder_and_nonce(self):
        rec = AndroidCapture(self.device, self.file, 27)
        self.assertFalse(self.device.finished.is_set())
        self.assertRegex(self.device.command_line, r"^screenrecord --size 540x1170 .* --time-limit 27 ")
        self.assertIsNone(rec.first_uptime_ms)
        rec.stop()
        rec.cancel()
        self.assertEqual(self.file.read_bytes(), self.device.mp4)
        self.assertAlmostEqual(rec.first_uptime_ms, 1234.567123)
        self.assertTrue(self.device.finished.is_set())
        signals = [args[1] for args in self.device.commands if "kill " in args[1]]
        self.assertEqual(len(signals), 1)
        self.assertIn("/proc/427/cmdline", signals[0])
        self.assertIn(self.device.command_line + ' " ]; then kill -2 427', signals[0])
        remote = self.device.command_line.split()[-1]
        self.assertRegex(remote, r"^/data/local/tmp/watch-[0-9a-f]{32}\.mp4$")
        self.assertEqual(self.device.commands[-1], ("shell", "rm", "-f", remote, remote + ".pid"))

    def test_cancel_is_idempotent_and_does_not_publish_a_video(self):
        rec = AndroidCapture(self.device, self.file, 20)
        rec.cancel()
        previous = list(self.device.commands)
        rec.cancel()
        with self.assertRaises(Failure):
            rec.stop()
        self.assertEqual(self.device.commands, previous)
        self.assertFalse(self.file.exists())

    def test_invalid_pid_does_not_signal_any_process(self):
        self.device.pid = "1; echo bad"
        with self.assertRaises(Failure):
            AndroidCapture(self.device, self.file, 10)
        self.assertFalse(any("kill " in args[1] for args in self.device.commands))
        self.assertEqual(self.device.commands[-1][:3], ("shell", "rm", "-f"))

    def test_never_publishes_truncated_data_or_overwrites_a_file(self):
        self.device.mp4 = b"....ftyp....mdat"
        with self.assertRaises(Failure):
            AndroidCapture(self.device, self.file, 10).stop()
        self.assertFalse(self.file.exists())
        self.assertEqual(self.device.commands[-1][:3], ("shell", "rm", "-f"))
        self.file.write_bytes(b"retained")
        with self.assertRaises(Failure):
            AndroidCapture(self.device, self.file, 10)
        self.assertEqual(self.file.read_bytes(), b"retained")

    def test_length_and_foreground_are_checked_before_start(self):
        for value in (True, 1.5, 0, 28):
            with self.assertRaises(Failure):
                AndroidCapture(self.device, self.file, value)
        self.foreground.return_value = "other.app"
        with self.assertRaises(Failure):
            AndroidCapture(self.device, self.file, 10)
        self.assertFalse(self.device.started.is_set())
