"""Capture the selected HarmonyOS display through HDC, including on emulators."""

import base64
import contextlib
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .common import run
from .errors import Failure, require
from .media_check import tool

_LANES = 3
_FRAME_LIMIT = 1024 * 1024
_BYTE_LIMIT = 64 * 1024 * 1024
_STAMP = re.compile(rb"\d{10}\.\d{9}")


def _failure():
    return Failure("CAPTURE_FAILED", "Could not record the selected HarmonyOS display.", 3)


def _size(info):
    dims = re.search(r"width: (\d{1,5}), height: (\d{1,5})", info)
    if not dims:
        raise _failure()
    width, height = map(int, dims.groups())
    scale = min(1, 952 / max(width, height, 1))
    width, height = (2 * round(n * scale / 2) for n in (width, height))
    if min(width, height) < 64:
        raise _failure()
    return width, height


def _clock(device):
    # Use the shortest HDC round trip to limit host scheduling skew.
    device.require_target()
    samples = []
    for _ in range(3):
        before = time.monotonic()
        raw = run([device.hdc, "-t", device.target, "shell", "date", "+%s.%N"], timeout=3)
        after = time.monotonic()
        if not _STAMP.fullmatch(raw.encode()):
            raise _failure()
        samples.append((after - before, (after + before) / 2 - float(raw)))
    return min(samples)


def _encode(frames, start, path):
    # FFmpeg's image demuxer defaults to 25 fps. Feed it millisecond presentation
    # times from the actual captures, preserving gaps and never synthesizing frames.
    with tempfile.TemporaryDirectory(dir=path.parent) as workspace:
        folder = Path(workspace)
        times = []
        for stamp, data in sorted(frames, key=lambda frame: frame[0]):
            ms = round((stamp - start) * 1000)
            if stamp < start or times and ms == times[-1]:
                continue
            (folder / f"{len(times):04}.jpg").write_bytes(data)
            times.append(ms)
        if len(times) < 2:
            raise _failure()
        pts = "+".join(f"eq(N\\,{i})*{ms}" for i, ms in enumerate(times))
        run(
            [
                tool("ffmpeg"),
                "-v",
                "error",
                "-nostdin",
                "-xerror",
                "-protocol_whitelist",
                "file",
                "-f",
                "image2",
                "-framerate",
                "1000",
                "-max_pixels",
                "1048576",
                "-c:v",
                "mjpeg",
                "-i",
                "%04d.jpg",
                "-vf",
                "setpts=" + pts,
                "-vsync",
                "vfr",
                "-enc_time_base",
                "1:1000",
                "-an",
                "-threads",
                "2",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-crf",
                "18",
                "-preset",
                "ultrafast",
                "-video_track_timescale",
                "1000",
                "-movflags",
                "+faststart",
                "capture.mp4",
            ],
            cwd=folder,
            timeout=25,
        )
        movie = folder / "capture.mp4"
        movie.chmod(0o600)
        os.link(movie, path)


class HarmonyCapture:
    """Sample real display frames on separate bounded HDC streams."""

    method = "snapshot_display"
    offset_ms = None

    def __init__(self, device, path, seconds):
        require(type(seconds) is int and 1 <= seconds <= 27, "screen recording duration")
        self.device = device
        self.path = Path(path)
        self.remote = "/data/local/tmp/harbor-screen-" + secrets.token_hex(16)
        self.streams = []
        self.frames = []
        self.size = 0
        self.ready = threading.Event()
        self.lock = threading.Lock()
        self.failed = False
        self.closed = False
        self.saved = False
        self.created = False
        device._foreground()
        try:
            self._start(seconds)
        except BaseException as error:
            self.cancel()
            if isinstance(error, (Failure, OSError, ValueError)):
                raise _failure() from None
            raise

    def _start(self, seconds):
        if self.path.exists() or self.path.is_symlink():
            raise _failure()
        d = self.remote
        if self.device._command("shell", f"umask 077; mkdir {d} && echo ready", timeout=4) != "ready":
            raise _failure()
        self.created = True
        info = self.device._command(
            "shell", f"touch {d}/active && snapshot_display -f {d}/size.jpeg; rm -f {d}/size.jpeg", timeout=6
        )
        width, height = _size(info)
        self.device._foreground()
        self.rtt, self.delta = _clock(self.device)
        self.started = time.monotonic()
        self.deadline = self.started + seconds
        deadline = int(self.deadline - self.delta) + 1
        # Each worker reuses a single JPEG. Independent streams overlap the
        # device-side snapshot and JPEG compression without queuing more work.
        for i in range(_LANES):
            script = f"""
                f={d}/{i}.jpeg
                trap 'rm -f "$f"' EXIT
                while [ -f {d}/active ]; do
                    a=$(date +%s.%N)
                    [ "${{a%.*}}" -lt {deadline} ] || break
                    snapshot_display -w {width} -h {height} -f "$f" >/dev/null 2>&1 || exit 1
                    b=$(date +%s.%N)
                    printf '%s %s ' "$a" "$b"
                    base64 -w0 "$f" || exit 1
                    echo
                done
                echo finished
            """
            process = subprocess.Popen(
                [self.device.hdc, "-t", self.device.target, "shell", script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={
                    k: v
                    for k, v in os.environ.items()
                    if not k.startswith("SIMCTL_CHILD_") and k not in ("SIMHARBOR_TOKEN", "SIMHARBOR_URL")
                },
                start_new_session=True,
            )
            worker = threading.Thread(target=self._read, args=(process.stdout,), daemon=True)
            self.streams.append((process, worker))
            worker.start()
            # Capture the clock anchor without competing snapshot jobs.
            if i == 0 and (not self.ready.wait(5) or self.failed or not self.frames):
                raise _failure()
            if i == 1:
                time.sleep(0.03)

    def _read(self, stream):
        try:
            with stream:
                while line := stream.readline(_FRAME_LIMIT + 1):
                    if line.strip() == b"finished":
                        return
                    if len(line) > _FRAME_LIMIT:
                        raise ValueError
                    a, b, data = line.split()
                    if not all(_STAMP.fullmatch(t) for t in (a, b)):
                        raise ValueError
                    a, b = float(a), float(b)
                    jpeg = base64.b64decode(data, validate=True)
                    if not 0 < b - a < 3 or not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
                        raise ValueError
                    stamp = (a + b) / 2 + self.delta
                    if not self.started - self.rtt <= stamp <= self.deadline + 3:
                        raise ValueError
                    with self.lock:
                        self.size += len(jpeg)
                        if self.size > _BYTE_LIMIT or len(self.frames) >= 900:
                            raise ValueError
                        if not self.frames:
                            self.begin = stamp
                            self.first_epoch_ms = (a + b) * 500
                            self.uncertainty_ms = round((b - a) * 500)
                        self.frames.append((stamp, jpeg))
                        self.ready.set()
        except (ValueError, OSError):
            pass
        self.failed = True
        self.ready.set()

    def _close(self):
        if self.closed:
            return
        self.closed = True
        if not self.created:
            return
        d = self.remote
        with contextlib.suppress(Failure, OSError):
            self.device._command("shell", "rm", "-f", d + "/active", timeout=3)
        deadline = time.monotonic() + 3
        for process, worker in self.streams:
            try:
                process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                self.failed = True
                process.kill()
                process.wait(timeout=2)
            worker.join(timeout=1)
            if worker.is_alive() or process.returncode:
                self.failed = True
        files = " ".join(f"{d}/{i}.jpeg" for i in range(_LANES))
        with contextlib.suppress(Failure, OSError):
            self.device._command("shell", f"rm -f {d}/active {d}/size.jpeg {files}; rmdir {d}", timeout=3)

    def stop(self):
        if self.saved:
            return
        if self.closed:
            raise _failure()
        self._close()
        try:
            self.device._foreground()
            if self.failed:
                raise _failure()
            _encode(self.frames, self.begin, self.path)
            self.saved = True
        except (Failure, OSError):
            raise _failure() from None
        finally:
            self.frames.clear()

    def cancel(self):
        self._close()
        self.frames.clear()
