"""Short, silent screen captures on a private Android emulator."""

import contextlib
import re
import secrets
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path

from . import android
from .common import atomic
from .errors import Failure, require

_LIMIT = 32 * 1024 * 1024
_RGB_PACKED = 8 * 1024 * 1024
_RGB_LIMIT = 160 * 1024 * 1024


def _first_uptime(data):
    """AOSP screenrecord writes Winscope frame times relative to elapsedRealtime.

    The legacy sample stores microseconds. Version 2 stores nanoseconds. Both
    use little endian fields. Older devices may omit these tracks altogether.
    """
    for magic, divisor in ((b"#VV1NSC0PET1ME2#", 1e6), (b"#VV1NSC0PET1ME!#", 1e3)):
        start = data.rfind(magic)
        if start < 0:
            continue
        cursor = start + len(magic)
        if divisor == 1e6:
            if data[cursor : cursor + 4] != b"\x02\x00\x00\x00":
                continue
            cursor += 12  # Version and realtime clock offset.
        if cursor + 12 > len(data):
            continue
        count, first = struct.unpack_from("<IQ", data, cursor)
        if 0 < count <= 16384 and cursor + 4 + 8 * count <= len(data) and first:
            return first / divisor
    return None


class AndroidCapture:
    def __init__(self, device, path, seconds, *, rgb=False):
        require(type(seconds) is int and 1 <= seconds <= 27, "capture length (1–27 seconds)")
        self.device = device
        self.path = Path(path)
        require(not self.path.exists() and not self.path.is_symlink(), "new capture path")
        if android.foreground(device) != device.state["package"]:
            raise Failure("APP_NOT_FOREGROUND", "Bring the bound Debug app to the foreground.", 3)
        self.first_uptime_ms = None
        self._lock = threading.Lock()
        self._closed = False
        self._remote = "/data/local/tmp/watch-" + secrets.token_hex(16) + ".mp4"
        self._pid = None
        # The managed Pixel profile is 1080x2340. Keep its aspect ratio and
        # reduce software encoder load without imposing a synthetic frame rate.
        width, height = android.dimensions(device)
        scale = min(1, 1170 / max(width, height))
        size = "x".join(str(max(2, round(n * scale / 2) * 2)) for n in (width, height))
        self.rgb = rgb
        if rgb:
            require((width, height) == (412, 892) and seconds <= 5, "short RGB capture on compact Android")
        mode = "--output-format=frames" if rgb else "--bit-rate 4000000"
        self._cmd = f"screenrecord --size {size} {mode} --time-limit {seconds} {self._remote}"
        # Retain the shell's exact PID across exec. Only a random private
        # destination, fixed flags and validated integers enter these commands.
        self._pool = ThreadPoolExecutor(max_workers=1)
        self._job = self._pool.submit(
            device.adb,
            "shell",
            f"umask 077; echo $$ > {self._remote}.pid && exec {self._cmd}",
            timeout=seconds + 15,
        )
        try:
            reply = device.command(
                "shell",
                f"for i in $(seq 1 160); do "
                f"if [ -s {self._remote} ]; then cat {self._remote}.pid; exit; fi; "
                "sleep 0.05; done; exit 1",
                timeout=12,
                check=False,
            )
            self.begin = time.monotonic()
            if reply and re.fullmatch(r"[1-9][0-9]{0,8}", reply) and int(reply) > 1:
                self._pid = int(reply)
            if self._pid is None or self._job.done():
                raise Failure("RECORDING_UNAVAILABLE", "Android did not start recording.", 3)
        except BaseException:
            self.cancel()
            raise

    def _interrupt(self):
        if self._job.done():
            return
        pid = self._pid
        if pid is None:
            raw = self.device.command("shell", "cat", self._remote + ".pid", timeout=5, check=False)
            if not raw or not re.fullmatch(r"[1-9][0-9]{0,8}", raw) or int(raw) < 2:
                return
            pid = int(raw)
        # Check the full argv including the per-capture nonce on the device
        # immediately before signalling. A reused PID alone never authorizes it.
        self.device.command(
            "shell",
            f"""if [ "$(tr '\\0' ' ' </proc/{pid}/cmdline)" = "{self._cmd} " ]; then kill -2 {pid}; fi""",
            timeout=6,
            check=False,
        )

    def _cleanup(self):
        self._pool.shutdown(wait=False)
        with contextlib.suppress(Failure, OSError):
            self.device.command("shell", "rm", "-f", self._remote, self._remote + ".pid", timeout=6)

    def cancel(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                with contextlib.suppress(Failure, OSError):
                    self._interrupt()
            finally:
                self._cleanup()

    def stop(self):
        with self._lock:
            if self._closed:
                raise Failure("RECORDING_ENDED", "This recording has already ended.", 3)
            self._closed = True
            try:
                self._interrupt()
                self._job.result(timeout=12)
                if self.rgb:
                    # Limit work both before and after compression, which takes
                    # place only once the emulator has finished recording.
                    raw = self.device.command(
                        "exec-out",
                        f"head -c {_RGB_LIMIT} {self._remote} | gzip -1 | head -c {_RGB_PACKED}",
                        binary=True,
                        timeout=30,
                    )
                    if len(raw) >= _RGB_PACKED or not raw.startswith(b"\x1f\x8b"):
                        raise Failure("RECORDING_FAILED", "Android RGB frame stream is unavailable.", 3)
                    atomic(self.path, raw, exclusive=True)
                    return
                data = self.device.command(
                    "exec-out", "head", "-c", _LIMIT, self._remote, binary=True, timeout=30
                )
                if len(data) >= _LIMIT or data[4:8] != b"ftyp" or b"mdat" not in data or b"moov" not in data:
                    raise Failure("RECORDING_FAILED", "Android did not produce a complete MP4.", 3)
                self.first_uptime_ms = _first_uptime(data)
                atomic(self.path, data, exclusive=True)
            except (OSError, TimeoutError, Failure):
                raise Failure("RECORDING_FAILED", "Could not finalize the Android screen recording.", 3) from None
            finally:
                self._cleanup()
