"""Keep app packages and evidence separate from device lifetimes."""

import contextlib
import os
import shutil
import zipfile
import zlib
from pathlib import Path

from . import android, android_apk, build, devices, harmony, harmony_tools, mobile_tools, trio_journey
from .common import home, locked, mkdir, parse_json, run, write_json
from .errors import Failure, require
from .session import Session, manage, provision
from .trio_project import ARCHIVE_ENTRIES, MAX_SIZE, digest, read
from .workspace import configure


@contextlib.contextmanager
def local_home(directory):
    # CLI calls the drivers serially. Harmony's managed target stays in the caller's home.
    previous = os.environ.get("SIMHARBOR_HOME")
    with build.retain_bazel_cache():
        try:
            os.environ["SIMHARBOR_HOME"] = str(directory)
            yield
        finally:
            if previous is None:
                os.environ.pop("SIMHARBOR_HOME", None)
            else:
                os.environ["SIMHARBOR_HOME"] = previous


def check_payload(platform, package, expected):
    """Inspect the actual app or package. Never count only the build inputs as proof."""
    member = ARCHIVE_ENTRIES[platform]
    if platform == "ios":
        data = read(package, member)
    else:
        try:
            with zipfile.ZipFile(package) as z:
                entries = [item for item in z.infolist() if item.filename == member]
                require(
                    len(entries) == 1 and entries[0].file_size <= MAX_SIZE, "one bounded shared page in package"
                )
                data = z.read(entries[0])
        except (zipfile.BadZipFile, RuntimeError, zlib.error) as exc:
            raise Failure("INVALID_PACKAGE", "Cannot read the packaged page.", 1) from exc
    actual = digest(data)
    if actual != expected:
        raise Failure(
            "PAYLOAD_MISMATCH",
            "The installed content would differ from shared/.",
            1,
            expected=expected,
            actual=actual,
        )
    return actual


def keep_log(folder, platform, source):
    path = folder / f"{platform}.log"
    shutil.copyfile(source, path)
    return str(path)


def remember(platform, key):
    # run/stop need a guard even if another process replaced the named sandbox.
    path = home() / f"trio-{platform}.json"
    if path.exists() or path.is_symlink():
        require(
            not path.is_symlink() and parse_json(path.read_bytes()) == {"identity": key}, "matching trio sandbox"
        )
    else:
        write_json(path, {"identity": key})


def stop(project, platform, root, args):
    if platform == "harmony":
        if not args.harmony_target:
            return {"phase": "skipped", "reason": "No HDC target requested."}
        with locked("harmony"):
            return {"phase": "stopped", **harmony.Device(args.harmony_target, project.bundle).stop()}
    with local_home(root):
        path = home() / f"trio-{platform}.json"
        if not path.exists():
            return {"phase": "stopped", "absent": True}
        require(not path.is_symlink(), "instance marker")
        key = parse_json(path.read_bytes())["identity"]
        if platform == "ios":
            session = Session("trio", identity=key)
            require(session.state()["config"].get("source") == str(project.root / "ios"), "iOS project")
            manage("trio", "stop", identity=key)
        else:
            with locked("android"):
                device = android.Device()
                require(
                    device.state.get("avd") == key
                    and device.state.get("project") == str(project.root / "android"),
                    "Android project",
                )
                device.down()
        return {"phase": "stopped"}


def ios(project, args, folder, expected, flow, result):
    persistent = args.trio_action == "run"
    cfg = configure(project.root / "ios", profile=args.profile)
    require(cfg["bundleId"] == project.bundle, "iOS bundle")
    identity = None
    if devices.path_for("trio").exists():
        require(persistent and (home() / "trio-ios.json").is_file(), "managed trio device")
        identity = Session("trio").identity
        remember("ios", identity)
    box = provision("trio", cfg, reuse=identity is not None, start=False)
    try:
        if identity and box.identity != identity:
            raise Failure("INSTANCE_CHANGED", "The iOS device changed during startup.", 3)
        if persistent:
            remember("ios", box.identity)
        info = box.state()
        result.update(device=info["device"], runtime=info["runtime"], profile=args.profile)
        receipt = box.call("build")
        product = Path(receipt["app"])
        result["log"] = keep_log(folder, "ios", receipt["log"])
        if "cache" in receipt:
            result["cache"] = receipt["cache"]
        result["contentSha256"] = check_payload("ios", product, expected)
        dest = folder / f"{project.name}.app.zip"
        run(["ditto", "-c", "-k", "--keepParent", product, dest], timeout=120)
        result.update(package=str(dest), phase="built")
        if args.trio_action == "build":
            return
        box.call("boot")
        box.call("app.install")
        box.call("app.launch")
        result.update(phase="running")
        if flow:
            trio_journey.run("ios", box, flow, folder, result)
    except Failure as exc:
        if "log" not in result:
            attempt = box.state().get("lastBuild", {})
            if attempt.get("log") and Path(attempt["log"]).is_file():
                result["log"] = keep_log(folder, "ios", attempt["log"])
        raise exc
    finally:
        if not persistent:
            manage("trio", "rm", identity=box.identity)
            result["released"] = True


def droid(project, args, folder, expected, flow, result):
    persistent = args.trio_action == "run"
    with locked("android"):
        device = android.Device()
        if device.state:
            require(persistent and (home() / "trio-android.json").is_file(), "managed trio AVD")
            remember("android", device.state["avd"])
        device.create(project.root / "android", project.bundle)
        identity = device.state["avd"]
        try:
            if persistent:
                remember("android", identity)
            result.update(device=identity, runtime="AOSP 35")
            receipt = android.build(device, offline=args.offline or mobile_tools.maven().is_dir())
            result["log"] = keep_log(folder, "android", receipt["log"])
            dest = folder / f"{project.name}.apk"
            shutil.copyfile(receipt["apk"], dest)
            result["contentSha256"] = check_payload("android", dest, expected)
            result.update(package=str(dest), sha256=receipt["sha256"], phase="built")
            if args.trio_action == "build":
                return
            device.boot()
            installed = android_apk.install(device, dest)
            require(installed["sha256"] == receipt["sha256"], "unchanged debug APK")
            android.launch(device)
            result.update(phase="running")
            if flow:
                trio_journey.run("android", device, flow, folder, result)
        except Failure as exc:
            if "log" not in result and exc.details.get("log") and Path(exc.details["log"]).is_file():
                result["log"] = keep_log(folder, "android", exc.details["log"])
            raise
        finally:
            if not persistent:
                current = android.Device()
                require(current.state.get("avd") == identity, "unchanged temporary AVD")
                current.down(remove=True)
                result["released"] = True


def ohos(project, args, folder, expected, flow, result):
    with locked("harmony"):
        if getattr(args, "harmony_hap", None):
            source = Path(args.harmony_hap).expanduser().absolute()
            _, info = harmony_tools.inspect_hap(source)
        else:
            info = harmony.build(project.root / "harmony", install_deps=args.install_deps)
            source = Path(info["hap"])
            result["log"] = keep_log(folder, "harmony", info["log"])
        require(info["bundle"] == project.bundle and info["module"] == "entry", "matching entry HAP")
        # Keep the original signing suffix. The emulator exception must never select a phone.
        dest = folder / ("entry-unsigned.hap" if source.name.endswith("-unsigned.hap") else "entry.hap")
        shutil.copyfile(source, dest)
        require(digest(dest.read_bytes()) == info["sha256"], "unchanged HAP")
        result["contentSha256"] = check_payload("harmony", dest, expected)
        result.update(package=str(dest), sha256=info["sha256"], phase="built")
        if args.trio_action == "build":
            return
        if not args.harmony_target:
            raise Failure(
                "TARGET_REQUIRED",
                "Choose an authorized test device with --harmony-target or use --platforms ios,android.",
                3,
            )
        device = harmony.Device(args.harmony_target, project.bundle)
        device.install(
            dest,
            args.replace_harmony,
            allow_unsigned_emulator=args.allow_unsigned_emulator,
            expected_sha256=info["sha256"],
        )
        device.launch()
        result.update(phase="running", device=device.target)
        if flow:
            try:
                trio_journey.run("harmony", device, flow, folder, result)
            finally:
                device.stop()
                result["stopped"] = True


def process(platform, project, args, root, folder, expected, flow, result):
    if args.trio_action == "stop":
        result.update(stop(project, platform, root, args))
    elif platform == "harmony":
        ohos(project, args, folder, expected, flow, result)
    else:
        with local_home(mkdir(root)):
            (ios if platform == "ios" else droid)(project, args, folder, expected, flow, result)
