"""Local-only transfers for the installed app of a managed iOS simulator."""

import contextlib
import ctypes
import hashlib
import os
import re
import secrets
import stat
import sys
import tempfile
from pathlib import Path

from . import devices, runtime
from .common import home, locked
from .errors import Failure, require
from .workspace import BUNDLE

LIMIT = 32 * 1024**2
ENTRIES = 256
ROOTS = ("Documents", "Library/Caches", "tmp")
RESERVED = {"apploopruntime", "apploopgatt", "apploopwatch", "keychains", "coresimulator"}


def register(commands):
    parser = commands.add_parser(
        "files",
        help="Inspect or transfer files of the installed iOS app (local only)",
        description="Defaults to listing Documents. App roots: Documents, tmp, Library/Caches.",
    )
    parser.add_argument("name", metavar="BOX")
    actions = parser.add_subparsers(dest="file_action")
    listing = actions.add_parser("list", help="List one directory (default Documents)")
    listing.add_argument("path", nargs="?", default="Documents")
    get = actions.add_parser("get", help="Copy one app file to a new local file")
    get.add_argument("path", metavar="REMOTE")
    get.add_argument("local")
    put = actions.add_parser("put", help="Copy one local file to a new app file")
    put.add_argument("local")
    put.add_argument("path", metavar="REMOTE")
    remove = actions.add_parser("remove", help="Remove one app file matching the inspected SHA-256")
    remove.add_argument("path", metavar="REMOTE")
    remove.add_argument("--sha256", required=True)


def component(name):
    return (
        name.strip()
        and name.isprintable()
        and not name.startswith(".")
        and "\\" not in name
        and name.casefold() not in RESERVED
    )


def remote_path(path, listing):
    parts = path.split("/")
    require(
        any(path.startswith(root + "/") or (listing and path == root) for root in ROOTS)
        and len(parts) <= 12
        and all(map(component, parts))
        and len(os.fsencode(path)) <= 1024,
        "relative app path in Documents, tmp or Library/Caches",
    )
    return Path(path)


def local_path(value, data):
    require(value and not value.endswith("/"), "local filename")
    path = Path(os.path.expanduser(value)).absolute()
    user = Path.home()
    roots = (user, Path(tempfile.gettempdir()).resolve(), Path("/private/tmp"))
    require(
        any(root in path.parents and root != Path("/") for root in roots)
        and all(map(component, path.parts[1:]))
        and not (user in path.parents and path.relative_to(user).parts[0].casefold() == "library")
        and data not in path.parents
        and home() not in path.parents,
        "ordinary local file in a user or temporary directory outside managed data",
    )
    return path


@contextlib.contextmanager
def directory(path):
    """Pin each component without following a link, then use only *at operations."""
    require(path.is_absolute() and ".." not in path.parts, "absolute storage directory")
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def listing(folder, path):
    entries = []
    truncated = False
    with os.scandir(folder) as items:
        for n, item in enumerate(items):
            if n >= ENTRIES:
                truncated = True
                break
            if not component(item.name):
                continue
            child = path / item.name
            if len(child.parts) > 12 or len(os.fsencode(child)) > 1024:
                continue
            try:
                info = item.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(info.st_mode):
                entries.append({"path": str(child), "kind": "directory"})
            elif regular(info):
                entries.append({"path": str(child), "kind": "file", "bytes": info.st_size})
    return {"entries": sorted(entries, key=lambda entry: entry["path"]), "truncated": truncated}


def metadata(folder, name):
    return os.stat(name, dir_fd=folder, follow_symlinks=False)


def signature(info):
    return (info.st_dev, info.st_ino, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def read_file(folder, name):
    before = metadata(folder, name)
    require(regular(before) and before.st_size <= LIMIT, "single-link regular file up to 32 MiB")
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)
    with os.fdopen(fd, "rb") as stream:
        if signature(os.fstat(fd)) == signature(before):
            data = stream.read(before.st_size + 1)
            if len(data) == before.st_size and signature(metadata(folder, name)) == signature(before):
                return data, before
    raise Failure("FILE_CHANGED", "The file changed during inspection. Check the app before retrying.", 3)


def move(folder, source, destination):
    """Like common._rename_exclusive, but relative to an already verified directory descriptor."""
    libc = ctypes.CDLL(None, use_errno=True)
    name, flag = ("renameatx_np", 4) if sys.platform == "darwin" else ("renameat2", 1)
    rename = getattr(libc, name, None)
    if not rename:
        raise Failure("UNAVAILABLE", "Exclusive rename is unavailable on this system.", 3)
    if rename(folder, os.fsencode(source), folder, os.fsencode(destination), flag):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def publish(folder, name, data):
    tmp = ".harbor-" + secrets.token_hex(16)
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    info = os.fstat(fd)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            staged, current = read_file(folder, tmp)
            if not os.path.samestat(current, info) or staged != data:
                raise Failure("FILE_CHANGED", "The staging file changed. Inspect before retrying.", 3)
            move(folder, tmp, name)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            if os.path.samestat(metadata(folder, tmp), info):
                os.unlink(tmp, dir_fd=folder)
        raise


def remove(folder, name, expected):
    content, info = read_file(folder, name)
    if hashlib.sha256(content).hexdigest() != expected:
        raise Failure("DIGEST_MISMATCH", "The file no longer matches the supplied SHA-256.", 3)
    del content
    # Pin the candidate under an unpredictable private name. Never unlink a replacement at the user path.
    tmp = ".harbor-" + secrets.token_hex(16)
    move(folder, name, tmp)
    try:
        data, current = read_file(folder, tmp)
        if (
            not os.path.samestat(info, current)
            or hashlib.sha256(data).hexdigest() != expected
            or signature(metadata(folder, tmp)) != signature(current)
        ):
            raise Failure("FILE_CHANGED", "The selected app file was replaced.", 3)
        os.unlink(tmp, dir_fd=folder)
        return {"removed": True, "bytes": info.st_size, "sha256": expected}
    except BaseException:
        try:
            move(folder, tmp, name)
        except OSError:
            raise Failure(
                "FILE_REVIEW",
                "Another file appeared. Inspect the preserved sibling before retrying.",
                4,
                recovery=tmp,
            ) from None
        raise


def handle(args):
    action = args.file_action or "list"
    require(action in ("list", "get", "put", "remove"), "file action")
    path = remote_path(getattr(args, "path", "Documents"), action == "list")
    if action == "remove":
        require(re.fullmatch(r"[a-fA-F0-9]{64}", args.sha256), "SHA-256 from get or put")
    with locked(args.name):
        state = devices.load(args.name)
        if devices.verify(state) != "Booted":
            raise Failure("NOT_BOOTED", "Boot this simulator before accessing app files.", 3)
        bundle = runtime.installed(state).get("bundleId")
        require(isinstance(bundle, str) and BUNDLE.fullmatch(bundle), "installed bundle ID")
        data = runtime.container(state, "data")
        result = {"bundleId": bundle, "path": str(path)}
        try:
            with directory(data / (path if action == "list" else path.parent)) as folder:
                if action == "list":
                    return {**result, **listing(folder, path)}
                if action == "remove":
                    return {**result, **remove(folder, path.name, args.sha256.lower())}
                local = local_path(args.local, data)
                with directory(local.parent) as host:
                    src, dest = (folder, path.name), (host, local.name)
                    if action == "put":
                        src, dest = dest, src
                    content, _ = read_file(*src)
                    publish(*dest, content)
                return {
                    **result,
                    "local": str(local),
                    "bytes": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
        except FileExistsError:
            raise Failure("ALREADY_EXISTS", "Choose a new destination filename.", 3) from None
        except OSError:
            raise Failure(
                "FILE_UNAVAILABLE", "Check that the path exists, is accessible and contains no symlinks.", 3
            ) from None
