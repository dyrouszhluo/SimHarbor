"""Synchronous, bounded screen recording on the currently bound AVD."""

import hashlib
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import android
from .common import mkdir
from .errors import Failure, require


def record(device, seconds, out=None, flow=None):
    require(type(seconds) is int and 1 <= seconds <= 60, "recording length (1–60 seconds)")
    steps = android.read_steps(flow) if flow else None
    token = secrets.token_hex(12)
    target = Path(out).expanduser().absolute() if out else mkdir(device.root / "artifacts") / (token + ".mp4")
    require(target.suffix.lower() == ".mp4" and target.parent.is_dir(), "MP4 output")
    if target.exists() or target.is_symlink():
        raise Failure("OUTPUT_EXISTS", "Choose a new output file.")
    remote = f"/data/local/tmp/harbor-{token}.mp4"
    android.foreground(device)
    result = {}
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            capture = pool.submit(
                device.command,
                "shell",
                "screenrecord",
                "--bit-rate",
                "4000000",
                "--time-limit",
                seconds,
                remote,
                timeout=seconds + 15,
            )
            if steps:
                deadline = time.monotonic() + 5
                while not capture.done() and time.monotonic() < deadline:
                    if device.command("shell", "test", "-f", remote, check=False) is not None:
                        break
                    time.sleep(0.1)
                else:
                    if capture.done():
                        capture.result()
                    raise Failure("CAPTURE_FAILED", "Recording not ready. No flow was started.", 3)
                report = android.run_steps(device, steps)
                result.update(
                    flowReport=report["report"],
                    assertions=report["assertions"],
                    phase=report["phase"],
                    recordingEndedBeforeFlow=capture.done(),
                )
            capture.result()
        data = device.command("exec-out", "head", "-c", 64 * 1024**2, remote, binary=True, timeout=60)
    finally:
        device.command("shell", "rm", "-f", remote)
    if data[4:8] != b"ftyp" or b"mdat" not in data or b"moov" not in data or len(data) >= 64 * 1024**2:
        raise Failure("CAPTURE_FAILED", "No complete bounded MP4 was produced.", 3)
    try:
        with target.open("xb") as stream:
            stream.write(data)
    except FileExistsError:
        raise Failure("OUTPUT_EXISTS", "Choose a new output file.") from None
    return {**result, "path": str(target), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
