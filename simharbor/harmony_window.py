"""Optional macOS capture for the visible, private HarmonyOS Motion Lab emulator only."""

import os
import re
import select
import subprocess
import sys
from pathlib import Path

from .common import home, run
from .errors import Failure, require


def build():
    if sys.platform != "darwin":
        raise Failure("TOOL_MISSING", "Window recording requires macOS 14 or later and Xcode.", 3)
    source = Path(__file__).with_name("HarmonyWindow.swift")
    binary = home() / "simharbor-window"
    run(["/usr/bin/xcrun", "swiftc", "-O", "-parse-as-library", source, "-o", binary], timeout=90)
    return binary


def _owner(device, instance):
    require(device.managed and device.bundle == "dev.simharbor.motionlab", "private Motion Lab emulator")
    device._foreground()
    pid = instance._launcher_pid()
    require(
        type(pid) is int and pid > 1 and instance.status().get("target") == device.target,
        "running Motion Lab launcher",
    )
    return pid


class WindowCapture:
    """Single SCStream. The helper checks access without requesting a new permission."""

    def __init__(self, device, instance, binary, path):
        self.device = device
        self.instance = instance
        self.pid = _owner(device, instance)
        screen = instance.current()
        size = [str(screen["hw.lcd.single." + key]) for key in ("width", "height")]
        require(all(re.fullmatch(r"[1-9][0-9]{2,4}", n) for n in size), "emulator dimensions")
        require(not path.exists() and not path.is_symlink(), "empty capture file")
        # No RPC credentials, host data paths or arbitrary bundle names are passed to Swift.
        self.process = subprocess.Popen(
            [binary, str(self.pid), instance.tool, *size, path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={k: os.environ[k] for k in ("HOME", "TMPDIR", "PATH", "LANG") if k in os.environ},
        )
        try:
            output = self.process.stdout
            message = output.readline(64) if select.select([output], [], [], 8)[0] else b"TIMEOUT"
            if message != b"READY\n":
                reason = re.fullmatch(rb"UNAVAILABLE ([a-z]+(?:_-?[0-9]{1,20})?)\n", message)
                problem = reason[1].decode() if reason else "timeout" if message == b"TIMEOUT" else "startup"
                raise Failure("WINDOW_" + problem.upper(), f"Motion Lab window unavailable ({problem}).", 3)
        except BaseException:
            self.cancel()
            raise

    def cancel(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.communicate()

    def stop(self):
        try:
            output, _ = self.process.communicate(input=b"stop\n", timeout=10)
        except subprocess.TimeoutExpired:
            self.cancel()
            raise Failure("RECORDING_TIMEOUT", "Window capture did not finish.", 3) from None
        if self.process.returncode or not re.fullmatch(rb"SAVED [1-9][0-9]{0,4}\n", output):
            raise Failure("RECORDING_FAILED", "Window capture did not produce a complete video.", 3)
        require(_owner(self.device, self.instance) == self.pid, "unchanged Motion Lab launcher")
