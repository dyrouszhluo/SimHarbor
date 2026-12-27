"""One-shot Linux worker. Only the pinned image reads this private stream from the host."""

import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path("/workspace")
LIMIT = 32 << 20


def target(name):
    file = ROOT / name
    if (
        not name
        or name.startswith("/")
        or any(part in ("", ".", "..") for part in name.split("/"))
        or file.resolve() != file
    ):
        raise ValueError("invalid path")
    return file


def run():
    src, dst = sys.stdin.buffer, sys.stdout.buffer
    info = json.loads(src.readline(8 << 20))
    for name, size, executable in info["files"]:
        file = target(name)
        file.parent.mkdir(exist_ok=True, parents=True)
        data = src.read(size)
        if len(data) != size:
            raise ValueError("incomplete workspace")
        with file.open("xb") as stream:
            stream.write(data)
        file.chmod(0o700 if executable else 0o600)
    dst.write(b"+")  # The pinned workspace is fully available.
    dst.flush()
    with tempfile.TemporaryFile(dir="/tmp") as log:
        try:
            code = subprocess.run(
                info["argv"],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env={**os.environ, "HOME": "/tmp", "PWD": str(ROOT)},
                timeout=info["timeout"],
            ).returncode
        except subprocess.TimeoutExpired:
            code = 124
        except OSError as exc:
            code = 127
            log.write(str(exc).encode()[:1024])
        dst.write(b"=")  # The foreground process has exited.
        dst.flush()
        end = log.seek(0, os.SEEK_END)
        log.seek(max(end - 32768, 0))
        result = {
            "exitCode": code,
            "log": log.read(32768).decode("utf-8", "replace"),
            "truncated": end > 32768,
            "outputs": {},
        }
    payload = []
    remaining = LIMIT
    if code == 0:
        try:
            for path in info["outputs"]:
                file = target(path)
                with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                    mode = os.fstat(stream.fileno())
                    if not stat.S_ISREG(mode.st_mode) or mode.st_nlink != 1 or mode.st_size > remaining:
                        raise ValueError("unsafe or oversized output")
                    data = stream.read(remaining + 1)
                if len(data) > remaining:
                    raise ValueError("output grew")
                remaining -= len(data)
                result["outputs"][path] = len(data)
                payload.append(data)
        except (OSError, ValueError):
            result.update(error="OUTPUT_UNAVAILABLE", outputs={})
            payload.clear()
    dst.write(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")
    for block in payload:
        dst.write(block)
    dst.flush()
