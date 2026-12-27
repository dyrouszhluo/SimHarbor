"""Small, shared I/O primitives. Builds run as the local developer, always without a shell."""

import contextlib
import ctypes
import datetime
import errno
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .errors import Failure, require


def home():
    return Path(os.environ.get("SIMHARBOR_HOME", "~/.simharbor")).expanduser().resolve()


def checked_name(name):
    require(isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}", name), "sandbox name")
    return name


def mkdir(path):
    if path.is_symlink():
        raise Failure("UNSAFE_PATH", f"Refusing symlink: {path}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")


def encode(value):
    return json.dumps(value, allow_nan=False, ensure_ascii=False, separators=(",", ":"))


def parse_json(value):
    def reject(_):
        raise ValueError

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError
        return result

    try:
        parsed = json.loads(value, parse_constant=reject, object_pairs_hook=unique)
        # Reject lone surrogates and floats that overflow to infinity.
        encode(parsed).encode("utf-8")
        return parsed
    except (ValueError, UnicodeError, RecursionError):
        raise Failure("INVALID_JSON", "Expected valid JSON without duplicate keys.") from None


def _rename_exclusive(source, destination):
    """Commit without replacing even an empty directory or a dangling link."""
    libc = ctypes.CDLL(None, use_errno=True)
    old, new = os.fsencode(source), os.fsencode(destination)
    if sys.platform == "darwin":
        result = libc.renamex_np(old, new, 4)  # RENAME_EXCL
    elif sys.platform == "linux":
        args = (-100, old, -100, new, 1)  # AT_FDCWD, RENAME_NOREPLACE
        if hasattr(libc, "renameat2"):
            result = libc.renameat2(*args)
        else:
            # Some musl versions lack the wrapper even on kernels with renameat2.
            number = {"aarch64": 276, "x86_64": 316}.get(os.uname().machine)
            if number is None:
                raise OSError(errno.ENOTSUP, "Exclusive rename unavailable")
            result = libc.syscall(number, *args)
    else:
        raise OSError(errno.ENOTSUP, "Exclusive rename unavailable")
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), destination)


@contextlib.contextmanager
def new_directory(destination):
    """Build privately on the destination filesystem, then publish the complete tree."""
    if destination.exists() or destination.is_symlink():
        raise Failure("ALREADY_EXISTS", "Choose a new project folder.")
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".stage-") as directory:
        staging = Path(directory) / "project"
        staging.mkdir(mode=0o700)
        yield staging
        try:
            _rename_exclusive(staging, destination)
        except FileExistsError:
            raise Failure("ALREADY_EXISTS", "Choose a new project folder.") from None


def atomic(path, data, *, exclusive=False):
    temp = tempfile.NamedTemporaryFile(prefix=".stage-", dir=path.parent, delete=False)
    try:
        with temp:
            temp.write(data)
        if exclusive:
            _rename_exclusive(temp.name, path)
        else:
            os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def write_json(path, value):
    atomic(path, (encode(value) + "\n").encode())


def tail(path, limit=8000):
    try:
        with path.open("rb") as file:
            file.seek(max(0, os.fstat(file.fileno()).st_size - limit))
            return file.read(limit).decode("utf-8", "replace")
    except FileNotFoundError:
        return ""


@contextlib.contextmanager
def locked(name, timeout=12, *, root=None):
    root = mkdir(home() if root is None else root)
    path = mkdir(root / "locks") / checked_name(name)
    deadline = time.monotonic() + timeout
    with path.open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Failure("BUSY", f"{name} is processing another request.", 3) from None
                time.sleep(0.06)
        yield


def stop_process(proc):
    if proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(4)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()


def run(argv, *, cwd=None, timeout=40, env=None, log=None, binary=False, check=True, stdin=None):
    """Return stdout or stream to a private logfile, with a bounded error tail."""
    args = [str(arg) for arg in argv]
    environment = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("SIMCTL_CHILD_") and k not in ("SIMHARBOR_TOKEN", "SIMHARBOR_URL")
    }
    environment.update(env or {})
    with contextlib.ExitStack() as stack:
        output = stack.enter_context(log.open("wb")) if log else subprocess.PIPE
        try:
            process = subprocess.Popen(
                args,
                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT if log else subprocess.PIPE,
                env=environment,
                cwd=cwd,
                start_new_session=True,
            )
        except FileNotFoundError:
            raise Failure(
                "TOOL_MISSING", f"Cannot start {args[0]}. Check PATH and the project directory.", 3
            ) from None
        try:
            out, err = process.communicate(input=stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            stop_process(process)
            raise Failure("TIMEOUT", f"{args[0]} exceeded {timeout} seconds.", 4) from None
        except BaseException:
            stop_process(process)
            raise
    if check and process.returncode:
        explanation = tail(log, 4000) if log else (err or out or b"")[-4000:].decode("utf-8", "replace")
        raise Failure(
            "COMMAND_FAILED",
            f"{args[0]} exited with {process.returncode}.",
            4,
            detail=explanation.strip(),
            **({"log": str(log)} if log else {}),
        )
    if not check and process.returncode:
        return None
    return (out or b"") if binary else (out or b"").decode("utf-8", "replace").strip()


def sim(*args, **kw):
    return run(["xcrun", "simctl", *args], **kw)
