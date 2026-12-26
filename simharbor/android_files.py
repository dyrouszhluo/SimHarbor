"""Local CLI-only transfer of individual regular files in a debuggable app."""

import hashlib
import re
from pathlib import Path

from .errors import Failure, require

LIMIT = 32 * 1024**2


def transfer(device, name, *, source=None, out=None):
    require((source is None) != (out is None), "one host file")
    require(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,119}", name), "app filename")
    package = device.state["package"]
    app = ["run-as", package]
    remote = "files/" + name
    if device.command("shell", *app, "id", "-u", check=False) is None:
        raise Failure("DEBUG_UNAVAILABLE", "Use a debuggable app with run-as access.", 3)
    if source is not None:
        local = Path(source).expanduser()
        require(local.is_file() and not local.is_symlink(), "regular input")
        with local.open("rb") as stream:
            data = stream.read(LIMIT + 1)
        require(0 < len(data) <= LIMIT, "nonempty input up to 32 MiB")
        device.command("shell", *app, "mkdir", "-p", "files")
    if device.command("shell", *app, "stat", "-c", "%F", "files") != "directory":
        raise Failure("UNSAFE_PATH", "Expected a regular app files directory.", 3)
    if source is not None:
        if device.command("shell", *app, "stat", remote, check=False) is not None:
            raise Failure("OUTPUT_EXISTS", "Choose a new app filename.")
        # Publish the complete verified staging file without replacing a late arrival.
        temp = device.command("shell", *app, "mktemp", "-p", "files", ".harbor.XXXXXXXXXX")
        require(re.fullmatch(r"files/\.harbor\.[A-Za-z0-9]{10}", temp), "private staging filename")
        try:
            device.command(
                "shell", "-T", *app, "dd", "of=" + temp, "bs=65536", "status=none", stdin=data, timeout=90
            )
            checksum = device.command("shell", *app, "sha256sum", temp)
            if checksum.split()[:1] != [hashlib.sha256(data).hexdigest()]:
                raise Failure("FILE_UNCONFIRMED", "Staging checksum mismatch.", 3)
            device.command("shell", *app, "mv", "-nT", temp, remote)
            if device.command("shell", *app, "stat", temp, check=False) is not None:
                raise Failure("OUTPUT_EXISTS", "Another file appeared during transfer.")
        finally:
            device.command("shell", *app, "rm", "-f", temp)
    else:
        target = Path(out).expanduser().absolute()
        stat = device.command("shell", *app, "stat", "-c", "%F:%s", remote)
        size = re.fullmatch(r"regular file:(\d{1,10})", stat)
        require(size and 0 < int(size[1]) <= LIMIT, "regular app file up to 32 MiB")
        data = device.command("shell", "-T", *app, "head", "-c", size[1], remote, binary=True, timeout=90)
        require(len(data) == int(size[1]), "complete app file")
    digest = hashlib.sha256(data).hexdigest()
    checksum = device.command("shell", *app, "sha256sum", remote)
    if checksum.split()[:1] != [digest]:
        raise Failure("FILE_UNCONFIRMED", "File changed or transfer incomplete. Inspect before retrying.", 3)
    if out is not None:
        try:
            with target.open("xb") as stream:
                stream.write(data)
        except FileExistsError:
            raise Failure("OUTPUT_EXISTS", "Choose a new output file.") from None
    return {"name": name, "sha256": digest, "bytes": len(data)}
