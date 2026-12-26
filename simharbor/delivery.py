"""Local delivery of verified project inputs and simulator-generated files."""

import hashlib
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

from . import assignment, devices, runtime
from .common import locked, new_directory
from .errors import Failure, require
from .workspace import fingerprint, source_files, workspace

MAX_BYTES = 1024**3


def verified(state, task):
    from .agent import ensure_inputs

    if task["phase"] == "verified" and task["attempts"]:
        value = ensure_inputs(state, task)
        if value == task["attempts"][-1].get("source"):
            return value
    raise Failure("NOT_VERIFIED", "Verify the current copy before delivering it.", 3)


def deliver(session, destination):
    """Do not ship the sandbox, logs, derived files or unrelated workspace content."""
    with locked(session.name):
        state = session.state()
        task = assignment.read_task(state)
        digest = verified(state, task)
        root = workspace(state)
        dest = Path(destination).expanduser().absolute()
        require(dest.parent.is_dir(), "output parent")
        dest = dest.parent.resolve() / dest.name
        for base in (devices.path_for(session.name), Path(state["config"]["source"]).resolve()):
            require(base not in dest.parents, "output outside source and sandbox")
        with new_directory(dest) as staging:
            files = 0
            for file in source_files(root):
                relative = file.relative_to(root)
                require(file.resolve() == file and file.stat().st_nlink == 1, "regular project source")
                require(file.suffix.lower() not in (".p8", ".p12", ".key", ".mobileprovision"), "unsigned source")
                copy = staging / relative
                copy.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
                shutil.copyfile(file, copy)
                copy.chmod(file.stat().st_mode & 0o755)
                files += 1
            if fingerprint(staging) != digest:
                raise Failure("SOURCE_CHANGED", "Inputs changed while copying the verified project.", 3)
        return {"path": str(dest), "source": digest, "files": files, "taskId": task["id"]}


def validate_name(filename, *, movie=False):
    require(
        type(filename) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,126}", filename), "document name"
    )
    if movie:
        require(filename.lower().endswith(".mp4"), "MP4 filename")


def copy_document(root, filename, destination, limit=MAX_BYTES):
    """Open relative to the resolved data container. Neither component may be a link."""
    validate_name(filename)
    dest = Path(destination).expanduser()
    flags = os.O_RDONLY | os.O_NOFOLLOW
    try:
        directory = os.open(root / "Documents", flags | os.O_DIRECTORY)
        try:
            fd = os.open(filename, flags | os.O_NONBLOCK, dir_fd=directory)
        finally:
            os.close(directory)
    except OSError:
        raise Failure(
            "DOCUMENT_UNAVAILABLE", "No readable document. Export the file in the app first.", 3
        ) from None
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= limit,
            "regular document within size limit",
        )
        digest = hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".pull-") as out:
            left = info.st_size
            while left:
                block = source.read(min(left, 1 << 20))
                if not block:
                    break
                digest.update(block)
                out.write(block)
                left -= len(block)
            after = os.fstat(fd)
            if left or (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise Failure("DOCUMENT_CHANGED", "Wait until the export has finished, then pull again.", 3)
            out.flush()
            try:
                os.link(out.name, dest)
            except FileExistsError:
                raise Failure("ALREADY_EXISTS", "Choose a new destination file.") from None
    return {"path": str(dest.absolute()), "bytes": info.st_size, "sha256": digest.hexdigest()}


def pull(session, filename, destination, limit=MAX_BYTES):
    validate_name(filename)
    with locked(session.name):
        state = session.state()
        if devices.verify(state) != "Booted":
            raise Failure("NOT_BOOTED", "Boot the simulator before pulling a document.", 3)
        return copy_document(runtime.container(state, "data"), filename, destination, limit)
