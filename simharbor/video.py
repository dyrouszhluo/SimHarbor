"""Bounded recordings owned by the instance worker. UI and debugger requests remain independent."""

import contextlib
import os
import select
import signal
import subprocess
import threading
import time
import uuid

from .common import mkdir, now, stop_process
from .devices import path_for
from .errors import Failure


class Capture:
    def __init__(self, state, max_seconds, *, destination=None, ignore_mask=False):
        self.key = uuid.uuid4().hex
        self.path = destination or mkdir(path_for(state["name"]) / "captures") / (self.key + ".mp4")
        self.pending = self.path.with_name("." + self.path.name)
        self.limit = max_seconds
        self.done = threading.Event()
        self.finish = threading.Event()
        self.result = None
        self.started = now()
        command = ["xcrun", "simctl", "io", state["udid"], "recordVideo", "--codec=h264"]
        if ignore_mask:
            command.append("--mask=ignored")
        self.process = subprocess.Popen(
            [*command, self.pending],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            self.ready()
        except BaseException:
            stop_process(self.process)
            self.process.stderr.close()
            raise
        self.begin = time.monotonic()
        threading.Thread(target=self.monitor, daemon=True).start()

    def ready(self):
        deadline = time.monotonic() + 20
        output = b""
        while time.monotonic() < deadline and self.process.poll() is None:
            readable, _, _ = select.select([self.process.stderr], [], [], 0.25)
            if readable:
                chunk = os.read(self.process.stderr.fileno(), 2048)
                if not chunk:
                    break
                output = (output + chunk)[-4096:]
                if b"recording started" in output.lower():
                    return
        raise Failure("RECORDING_UNAVAILABLE", "simctl could not start recording.", 4)

    def monitor(self):
        try:
            self.finish.wait(self.limit)
            elapsed = round(time.monotonic() - self.begin, 2)
            if self.process.poll() is None:
                self.process.send_signal(signal.SIGINT)
                self.process.communicate(timeout=30)
                if not self.process.returncode and self.pending.is_file() and self.pending.stat().st_size > 256:
                    self.pending.rename(self.path)
                    self.result = {
                        "state": "saved",
                        "path": str(self.path),
                        "url": "/v1/video/" + self.path.name,
                        "size": self.path.stat().st_size,
                        "seconds": elapsed,
                    }
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            with contextlib.suppress(OSError):
                stop_process(self.process)
                self.process.stderr.close()
                self.pending.unlink(missing_ok=True)
            if not self.result:
                self.result = {"state": "failed"}
            self.done.set()

    def status(self):
        return {
            "recordingId": self.key,
            "started": self.started,
            "maxSeconds": self.limit,
            **(self.result or {"state": "recording"}),
        }

    def stop(self):
        self.finish.set()
        if not self.done.wait(36):
            raise Failure("RECORDING_TIMEOUT", "simctl did not finalize the recording.", 4)
        if self.result["state"] != "saved":
            raise Failure("RECORDING_FAILED", "The MP4 could not be finalized.", 4)
        return self.status()


def record(state, seconds):
    recording = Capture(state, seconds)
    try:
        recording.done.wait(seconds + 35)
    finally:
        result = recording.stop()
    return result
