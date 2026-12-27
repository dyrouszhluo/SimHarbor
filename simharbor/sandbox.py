"""Check local prerequisites or manage a standalone SimHarbor workspace."""

import argparse
import os
import platform
import re
import shutil
import sys
from pathlib import Path

from . import android_device, cloud_lab, media_check, mobile_tools
from .common import encode
from .errors import Failure

ROOT = Path(__file__).resolve().parents[1]


def _files(*names):
    # A source archive must remain usable after moving it away from the developer's checkout.
    return all((ROOT / name).is_file() and (ROOT / name).resolve().is_relative_to(ROOT) for name in names)


def _executable(path):
    return path.is_file() and os.access(path, os.X_OK)


def _jdk(root):
    if not root:
        return False
    root = Path(root)
    if not all(_executable(root / "bin" / name) for name in ("java", "javac")):
        return False
    release = root / "release"
    try:
        if release.is_file():
            with release.open("rb") as stream:
                match = re.search(rb'^JAVA_VERSION="([0-9]{1,3})\b', stream.read(8192), re.M)
                return bool(match and int(match[1]) >= 17)
    except OSError:
        pass
    return False


def doctor():
    """Inspect only fixed paths and JDK metadata. Do not invoke any installed tool."""
    mac = sys.platform == "darwin"
    try:
        config = cloud_lab.engine_config()
    except (OSError, Failure):
        config = None
    lima = config is not None and config.kind == "lima"
    checks = {}

    def check(name, found, setup, *, required=False):
        checks[name] = {"found": bool(found), "required": required, "setup": setup}

    check("Python 3.9+", sys.version_info >= (3, 9), "Install Python 3.9 or later.", required=True)
    check("Linux or macOS", mac or sys.platform.startswith("linux"), "Use Linux or macOS.", required=True)
    check(
        "Engine selection",
        config,
        "Check engine.json and the selected local engine. See docs/engine.md.",
        required=True,
    )
    check(
        "Coordinator and workers",
        _files(
            "scripts/cloud",
            "scripts/smoke-cloud",
            "deploy/cloud.Dockerfile",
            "simharbor/cloud_cli.py",
            "simharbor/cloud_engine.py",
            "simharbor/cloud_compare.py",
            "simharbor/cloud_audio.py",
            "simharbor/cloud_frames.py",
            "simharbor/cloud_preview.py",
            "simharbor/sandbox_collect.py",
            "simharbor/sandbox_project.py",
            "simharbor/sandbox_review.py",
            "simharbor/sandbox_run.py",
            "simharbor/web/native-review.css",
            "simharbor/web/trio-compare.css",
            "simharbor/web/trio-compare.html",
            "simharbor/web/trio-compare.js",
            *(f"simharbor/{module}.py" for module in cloud_lab.PAYLOAD),
        ),
        "Extract the complete SimHarbor distribution, including deploy/ and scripts/.",
        required=True,
    )
    home = cloud_lab.directory()
    check(
        "Private cloud home",
        not home.exists()
        or (home.is_dir() and home.stat().st_uid == os.getuid() and not home.stat().st_mode & 0o077),
        "Set SIMHARBOR_CLOUD_HOME to a new private directory or check its owner and permissions (0700).",
        required=True,
    )
    check(
        "System Docker CLI",
        shutil.which("docker"),
        "Optional with Lima. Set SIMHARBOR_CLOUD_ENGINE=docker to use a system Docker installation."
        if lima
        else "Install Docker and start its local daemon.",
        required=not lima,
    )
    if lima:
        engine = config.tools
        check(
            "Lima path length",
            len(os.fsencode(config.root / "lima")) <= 65,
            "Use a short absolute SIMHARBOR_ENGINE_HOME for Lima sockets.",
            required=True,
        )
        cached = all(
            _executable(engine / path)
            for path in ("bin/limactl", "bin/docker", "docker-config/cli-plugins/docker-buildx")
        )
        check(
            "Lima launcher",
            platform.machine() in ("arm64", "x86_64")
            and _files("deploy/lima.yaml")
            and _executable(ROOT / "scripts/isolated")
            and (cached or all(shutil.which(name) for name in ("curl", "tar", "shasum", "install"))),
            "Restore scripts/isolated and macOS command line tools, or set SIMHARBOR_CLOUD_ENGINE=docker.",
            required=True,
        )
        check(
            "Lima tools cached", cached, "First up downloads verified tools and initializes a private Linux VM."
        )

    check(
        "Local project templates",
        _files(
            "LICENSE",
            "simharbor/template_copy.py",
            "simharbor/trio_project.py",
            "simharbor/scaffold.py",
            "simharbor/harmony.py",
            "examples/Beacon/Beacon.xcodeproj/project.pbxproj",
            "examples/Beacon/TouchRig/RuntimeKit.swift",
            "templates/Blank/App.swift",
            "templates/Harmony/AppScope/app.json5",
            "templates/Trio/blank.json",
            "templates/Trio/shared/index.html",
            "templates/Trio/shared/Manrope.woff2",
            "templates/Trio/ios/App.swift",
            "templates/Trio/android/app/build.gradle",
            *(f"examples/cloud/{kind}-starter.json" for kind in ("ios", "android", "harmony")),
        ),
        "Restore templates/, examples/ and simharbor/ from the same release before using sandbox new.",
    )
    check(
        "TouchRig",
        _files(
            "vendor/TOUCHRIG.json",
            "vendor/touchrig/apploop/cli.py",
            "vendor/touchrig/providers/runtime-kit/RuntimeKit.swift",
            "vendor/touchrig/providers/android-runtime/android/src/main/kotlin/dev/apploop/runtime/android/AndroidRuntimeBridge.kt",
        ),
        "Restore vendor/ from the same distribution and verify with ./scripts/check-touchrig.",
    )
    check(
        "Cutleaf sources and media",
        _files(
            "examples/Cutleaf/ios/Sources/App.swift",
            "examples/Cutleaf/android/app/build.gradle",
            "examples/Cutleaf/harmony/entry/src/main/ets/entryability/EntryAbility.ets",
            "examples/Cutleaf/Media/Coast.mp4",
        ),
        "Restore examples/Cutleaf from the same distribution.",
    )
    try:
        mobile_tools.directory()
    except Failure as exc:
        check("Mobile tools directory", False, str(exc))
    else:
        _native_checks(check, mac)
    return {
        "ok": all(c["found"] for c in checks.values() if c["required"]),
        "static": True,
        "engine": config.kind if config else "unknown",
        "checks": checks,
    }


def _native_checks(check, mac):
    from .build import bazel_tool
    from .cloud_harmony import settings

    check(
        "FFmpeg and ffprobe",
        media_check.available(),
        "Install both tools or run ./scripts/setup-media on Apple Silicon.",
    )
    check("Native worker host", mac, "Run native app jobs on a trusted Mac with the matching SDK.")
    try:
        bazel = bazel_tool()
    except Failure:
        bazel = None
    check("Bazel launcher", bazel, "For the optional iOS Bazel profile, run ./scripts/setup-bazelisk on Mac.")
    developer = Path(os.getenv("DEVELOPER_DIR") or "/Applications/Xcode.app/Contents/Developer").expanduser()
    check(
        "Xcode and simctl",
        mac and all(_executable(developer / "usr/bin" / name) for name in ("xcodebuild", "simctl")),
        "On macOS install full Xcode and an iOS simulator runtime. Review the license and set DEVELOPER_DIR if needed.",
    )
    android = android_device.tools()
    check(
        "Android JDK 17+",
        _jdk(android["jdk"]),
        "Set JAVA_HOME to JDK 17+ or use ./scripts/android-setup on Apple Silicon.",
    )
    check(
        "Gradle", _executable(android["gradle"]), "Install Gradle 8.11.1 on PATH or use ./scripts/android-setup."
    )
    check(
        "Android SDK and emulator",
        all(_executable(android[key]) for key in ("adb", "avdmanager", "emulator", "aapt"))
        and all(android[key].is_file() for key in ("platform", "image")),
        "Review Google's SDK terms. Install API 35 and its system image following docs/android.md.",
    )
    check(
        "Offline Maven directory",
        mobile_tools.maven().is_dir(),
        "For Android --offline, prepare the selected tool directory with ./scripts/android-offline.",
    )
    try:
        config = settings()
    except (Failure, OSError, ValueError):
        config = {}
    tools = config.get("tools", {})
    check("HarmonyOS JDK 17+", _jdk(config.get("java")), "Select JDK 17+ using JAVA_HOME.")
    check(
        "HarmonyOS SDK and Hvigor",
        tools.get("sdk") and tools.get("hvigorw"),
        "Review Huawei's terms and set SIMHARBOR_HARMONY_TOOLS to the extracted Command Line Tools.",
    )
    check("HDC", tools.get("hdc"), "Install HDC from the HarmonyOS SDK or set HDC.")
    check("ohpm", tools.get("ohpm"), "Install ohpm for HarmonyOS jobs that request dependency installation.")
    check(
        "HarmonyOS Emulator",
        tools.get("emulator"),
        "Install the matching DevEco Emulator or set HARMONY_EMULATOR.",
    )
    images = config.get("imageRoot")
    check(
        "HarmonyOS image root",
        images and (Path(images) / "system-image").is_dir(),
        "Set SIMHARBOR_HARMONY_IMAGE_ROOT to the licensed root containing system-image/.",
    )


def _show(report):
    print(f"SimHarbor · {report['engine']} · static checks only")
    for required, heading in (
        (True, "Required for workspace and inspection"),
        (False, "Optional tools and examples"),
    ):
        print(f"\n{heading}")
        for name, check in report["checks"].items():
            if check["required"] == required:
                print(f"  {'found' if check['found'] else 'missing':7} {name}")
                if not check["found"]:
                    print("          " + check["setup"])
    print("\nSee docs/standalone.md for setup, licensing and offline use.")


def main(argv=None):
    from . import sandbox_run

    parser = argparse.ArgumentParser(prog="scripts/sandbox", description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("doctor", help="Check files without contacting devices or services").add_argument(
        "--json", action="store_true"
    )
    up = actions.add_parser("up", help="Start the loopback coordinator and inspection workers")
    up.add_argument("--port", type=int, help="first launch only (default 7429)")
    up.add_argument("--workers", type=int, help="inspection workers, 0 through 8 (default 2)")
    status = actions.add_parser("status", help="Query this installation or local native batches")
    selection = status.add_mutually_exclusive_group()
    selection.add_argument("--batch-id", help="show a single native batch and its last known stages")
    selection.add_argument("--recent", type=int, help="show the last 1 to 25 native batches")
    actions.add_parser("smoke", help="Run the two-agent self-test on the running installation")
    sandbox_run.register(actions)
    actions.add_parser("down", help="Remove the deployment containers and keep workspace data")
    args = parser.parse_args(argv)
    if args.action == "doctor":
        report = doctor()
        if args.json:
            print(encode(report))
        else:
            _show(report)
        return 0 if report["ok"] else 3
    if args.action in ("new", "sync", "check", "collect", "run", "cutleaf") or (
        args.action == "status" and (args.batch_id is not None or args.recent is not None)
    ):
        return sandbox_run.main(args)

    # Always select this installation's owner, even in a shell configured for a remote agent.
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("SIMHARBOR_CLOUD_PROFILE", None)
    command = [sys.executable, str(ROOT / "scripts/cloud"), args.action]
    if args.action == "smoke":
        command = [sys.executable, str(ROOT / "scripts/smoke-cloud"), "--profile", str(cloud_lab.owner_file())]
    elif args.action == "up":
        for key in ("port", "workers"):
            if getattr(args, key) is not None:
                command.extend(["--" + key, str(getattr(args, key))])
    os.execve(sys.executable, command, env)
