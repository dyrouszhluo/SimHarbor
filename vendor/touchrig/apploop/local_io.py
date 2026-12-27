"""Bounded Git queries and atomic JSON writes shared by local state."""

import json
import os
import re
import selectors
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from .extension_api import Fault
from .process_control import signal_group

COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
GIT = "/usr/bin/git"
_LIMIT = 16 * 1024 * 1024
_ENV = {
    "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/var/empty", "TMPDIR": "/var/empty",
    "LANG": "C", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1",
}


def write_json(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        name = out.name
        try:
            out.write(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())
            out.flush()
            os.fsync(out.fileno())
            os.replace(name, path)
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if os.path.exists(name):
                os.unlink(name)


def git(project, *args, timeout=90):
    """Run a read-only Git query, cap its output and never expose stderr."""
    argv = [GIT, "-c", "core.fsmonitor=false", "-C", str(project), *args]
    proc = None
    try:
        proc = subprocess.Popen(argv, cwd=project, env=_ENV, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        deadline = time.monotonic() + timeout
        data = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise subprocess.TimeoutExpired(argv, timeout)
                chunk = os.read(proc.stdout.fileno(), min(65536, _LIMIT + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > _LIMIT:
                    raise Fault("GIT_ERROR", "A Git query exceeded its output limit.", 4)
        if proc.wait(timeout=max(0, deadline - time.monotonic())):
            raise Fault("GIT_ERROR", "A Git query returned failure.", 4)
        return bytes(data)
    except subprocess.TimeoutExpired:
        raise Fault("GIT_ERROR", "A Git query exceeded its time limit.", 4) from None
    except OSError:
        raise Fault("GIT_ERROR", "Git could not be started.", 4) from None
    finally:
        if proc is not None:
            try:
                signal_group(proc, signal.SIGKILL)
                proc.wait()
            finally:
                proc.stdout.close()


def clean_commit(project, commit):
    """Return the tree of a checked-out, fully clean HEAD commit."""
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        raise Fault("GIT_COMMIT", "Provide a full lowercase Git commit ID.", 2)
    root = git(project, "rev-parse", "--show-toplevel").rstrip(b"\n")
    if Path(os.fsdecode(root)).resolve() != project.resolve():
        raise Fault("GIT_COMMIT", "Select the repository root.", 2)
    if git(project, "rev-parse", "--verify", "HEAD^{commit}").strip() != commit.encode():
        raise Fault("GIT_COMMIT", "The requested commit must be the checked-out HEAD.", 2)
    if git(project, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"):
        raise Fault("GIT_DIRTY", "Commit or remove working tree changes first.", 2)
    if any(line[:1] != b"H" for line in git(project, "ls-files", "-v", "-z").split(b"\0") if line):
        raise Fault("GIT_DIRTY", "A complete index with no hidden file state is required.", 2)
    return git(project, "rev-parse", commit + "^{tree}").strip().decode("ascii")
