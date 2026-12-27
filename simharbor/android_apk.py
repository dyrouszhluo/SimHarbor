"""Install one host-approved APK with package and immutable byte checks."""

import contextlib
import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path

from .common import run, write_json
from .errors import Failure, require

MAX_APK = 512 * 1024**2


def fingerprint(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_size <= MAX_APK, "regular APK up to 512 MiB")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def inspect(device, apk, package):
    info = run([device.paths["aapt"], "dump", "badging", apk])
    match = re.match(r"package: name='([^']+)'", info)
    if not match or match[1] != package:
        raise Failure("PACKAGE_MISMATCH", "APK application ID does not match the bound package.")
    if device.state.get("touchrig") is True and "application-debuggable" not in info.splitlines():
        raise Failure(
            "ANDROID_DEBUG_REQUIRED",
            "TouchRig requires a debuggable APK. Disable it locally for Release builds.",
            3,
        )


@contextlib.contextmanager
def snapshot(device, source, package):
    """Copy once into private staging. Inspect, hash and install exactly that copy."""
    path = Path(source).expanduser().absolute()
    require(path.suffix.lower() == ".apk" and not path.is_symlink() and path.is_file(), "regular local APK")
    with tempfile.TemporaryDirectory(dir=device.root) as folder:
        apk = Path(folder) / "install.apk"
        digest = hashlib.sha256()
        original_id = fingerprint(path)
        with (
            os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as original,
            apk.open("xb") as output,
        ):
            opened = os.fstat(original.fileno())
            require((opened.st_dev, opened.st_ino) == original_id[:2], "unchanged local APK")
            while chunk := original.read(1024 * 1024):
                require(output.tell() + len(chunk) <= MAX_APK, "single APK up to 512 MiB")
                digest.update(chunk)
                output.write(chunk)
        require(fingerprint(path) == original_id, "finished writing local APK")
        inspect(device, apk, package)
        yield apk, digest.hexdigest()


def install(device, source=None):
    from .android import build

    pinned = device.state.get("apkDigest")
    if source is None and not pinned:
        result = build(device)
        source = result["apk"]
        pinned = result["sha256"]
    else:
        result = {}
    package = device.state["package"]
    with snapshot(device, source or device.state["project"], package) as (apk, digest):
        if pinned and digest != pinned:
            raise Failure("APK_CHANGED", "APK changed. Bind the new file under a fresh SIMHARBOR_HOME.", 3)
        replace(device, apk)
    return {**result, "installed": True, "package": package, "sha256": digest}


def replace(device, apk):
    if device.state.get("touchrig") is True:
        from .android_touchrig import disconnect

        disconnect(device)
    # No uninstall, downgrade, or signature-check bypass, even on failure.
    output = device.command("install", "-r", "-t", apk, timeout=120)
    if "Success" not in output.splitlines():
        raise Failure("INSTALL_UNCONFIRMED", "Check app-status before retrying installation.", 3)


def installed_digest(device):
    output = device.command("shell", "pm", "path", "--user", "0", device.state["package"], check=False)
    path = re.fullmatch(r"package:(/data/app/(?:[A-Za-z0-9._=+~-]+/){1,3}base\.apk)", output or "")
    if not path or any(part in (".", "..") for part in path[1].split("/")):
        raise Failure("NO_BASE_APK", "Sync requires an installed single APK for the bound package.", 3)
    digest = device.command("shell", "sha256sum", path[1], timeout=60).split()
    if len(digest) != 2 or not re.fullmatch("[a-f0-9]{64}", digest[0]) or digest[1] != path[1]:
        raise Failure("DIGEST_UNAVAILABLE", "Cannot verify the installed APK.", 3)
    return digest[0]


def sync(device, source, launch):
    from . import android

    pinned = device.state.get("apkDigest")
    if pinned and str(source) != device.state["project"]:
        raise Failure("APK_PATH_CHANGED", "Update the originally registered APK path.", 3)
    require(source.parent == source.parent.resolve(), "unchanged APK directory")
    with snapshot(device, source, device.state["package"]) as (apk, digest):
        require(source.parent == source.parent.resolve(), "unchanged APK directory")
        installed = installed_digest(device)
        if pinned and installed != pinned:
            raise Failure("APK_CHANGED", "Installed APK no longer matches the device binding.", 3)
        if installed == digest:
            return {"sha256": digest, "installed": False, "launched": False}
        replace(device, apk)
        if installed_digest(device) != digest:
            raise Failure("INSTALL_UNCONFIRMED", "Installed APK digest mismatch. Check the device.", 3)
        if pinned:
            device.state["apkDigest"] = digest
            write_json(device.file, device.state)
        if launch:
            try:
                android.launch(device)
            except Failure as exc:
                exc.details.update(installed=True, sha256=digest)
                raise
    return {"sha256": digest, "installed": True, "launched": launch, "previousSha256": installed}
