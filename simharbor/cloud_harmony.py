"""A local, opt-in Stage builder with a private HDC server and a disposable phone."""

import contextlib
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from . import cloud_jobs, harmony_emulator, harmony_tools, mobile_tools
from .common import encode, mkdir, run, stop_process
from .errors import Failure, require
from .harmony_device import Device, private_server
from .trio_runner import local_home
from .workspace_native import boot_slot, device_slot, progress, stage

VERSION = "HarmonyOS 6.1.1(24)"


def settings():
    """Read operator settings. Job input never selects an executable, device or image path."""
    root = mobile_tools.directory()
    depot = Path(os.environ.get("SIMHARBOR_CLOUD_HOME", "~/.simharbor-cloud")).expanduser()
    depot = depot / "toolchains/harmony-6.1.1"
    bases = (*mobile_tools.harmony_roots(), depot)
    tools = harmony_tools.tools(extra_roots=(depot / "command-line-tools",))
    image = os.getenv("SIMHARBOR_HARMONY_IMAGE_ROOT")
    candidates = [Path(image).expanduser()] if image else [base / "images" for base in bases]
    folder = next((p.resolve() for p in candidates if (p / "system-image").is_dir()), None)
    java = Path(os.getenv("JAVA_HOME") or root / "android/jdk/Contents/Home").expanduser()
    profile = os.getenv("SIMHARBOR_HARMONY_PROFILE")
    if not profile:
        for base in bases:
            local = base / "profile"
            if local.is_dir() and not local.is_symlink() and local.stat().st_uid == os.getuid():
                profile = str(local)
                break
    return {
        "tools": tools,
        "imageRoot": str(folder) if folder else None,
        "version": os.getenv("SIMHARBOR_HARMONY_VERSION", VERSION),
        "window": os.getenv("SIMHARBOR_HARMONY_WINDOW") == "1",
        "unsigned": os.getenv("SIMHARBOR_HARMONY_UNSIGNED") == "1",
        "java": str(java.resolve()) if (java / "bin/java").is_file() else None,
        "profile": profile,
    }


@contextlib.contextmanager
def _environment(config, home):
    """Only a single job runs in this worker process. Restore its operator environment."""
    tools = config["tools"]
    hd = Path(tools["hdc"]).parent
    changes = {
        "HDC": tools["hdc"],
        "HDC_HOME": str(hd),
        "HVIGORW": tools["hvigorw"],
        "HARMONY_EMULATOR": tools["emulator"],
        "DEVECO_SDK_HOME": tools["sdk"],
        "TMPDIR": str(mkdir(home / "tmp")) + os.sep,
    }
    if tools["ohpm"]:
        changes["OHPM"] = tools["ohpm"]
    folders = [str(hd), str(Path(tools["hvigorw"]).parent)]
    if config["java"]:
        changes["JAVA_HOME"] = config["java"]
        folders.insert(0, str(Path(config["java"]) / "bin"))
    profile = config.get("profile") or os.getenv("SIMHARBOR_HARMONY_PROFILE")
    if profile:
        changes["HOME"] = str(mkdir(Path(profile).expanduser().resolve()))
    changes["PATH"] = os.pathsep.join([*folders, os.environ.get("PATH", "")])
    previous = {k: os.environ.get(k) for k in changes}
    try:
        os.environ.update(changes)
        with local_home(home):
            yield
    finally:
        for key, value in previous.items():
            if value is not None:
                os.environ[key] = value
            else:
                os.environ.pop(key, None)


@contextlib.contextmanager
def _connector(executable, root):
    # HDC uses a socket and a per-temp-directory singleton. Never kill an
    # existing server or send an unqualified device command to the default one.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = str(listener.getsockname()[1])
    previous = os.environ.get("OHOS_HDC_SERVER_PORT")
    os.environ["OHOS_HDC_SERVER_PORT"] = port
    try:
        with (root / "hdc.log").open("xb") as output:
            process = subprocess.Popen(
                [executable, "-s", "127.0.0.1:" + port, "-m"],
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            )

        def owns_listener():
            owner = run(
                ["/usr/sbin/lsof", "-nP", "-a", "-p", process.pid, "-iTCP:" + port, "-sTCP:LISTEN", "-Fpn"],
                check=False,
                timeout=10,
            )
            rows = (owner or "").splitlines()
            return (
                [r for r in rows if r.startswith("p")] == [f"p{process.pid}"]
                and [r for r in rows if r.startswith("n")] == ["n127.0.0.1:" + port]
                and process.poll() is None
            )

        try:
            deadline = time.monotonic() + 35
            while True:
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise Failure("HDC_START", "Could not confirm a private HDC server.", 3)
                if owns_listener():
                    listing = run(
                        [executable, "-p", "list", "targets", "-v"],
                        env={"OHOS_HDC_SERVER_PORT": port},
                        check=False,
                        timeout=10,
                    )
                    if listing is not None and process.poll() is None:
                        break
                time.sleep(0.25)
            with private_server(executable, port, process, owns_listener):
                yield process
        finally:
            stop_process(process)
    finally:
        if previous is None:
            os.environ.pop("OHOS_HDC_SERVER_PORT", None)
        else:
            os.environ["OHOS_HDC_SERVER_PORT"] = previous


def _ready(device, instance):
    # A connected HDC endpoint predates package manager, WindowManager and
    # launcher readiness on a new Huawei phone, sometimes by over a minute.
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        try:
            if device._command("shell", "param", "get", "bootevent.boot.completed") == "true":
                if "ID: 100:" in device._command("shell", "bm", "dump", "-a"):
                    break
        except Failure as exc:
            if exc.code not in ("HDC_ERROR", "COMMAND_FAILED", "TIMEOUT"):
                raise
        time.sleep(1)
    else:
        raise Failure("BOOT_TIMEOUT", "HarmonyOS did not complete the cold boot.", 3)
    # Only on this brand new, unprovisioned phone. No PIN entry or interaction
    # with host devices. Prevent sleep during a long video export.
    device._command("shell", "power-shell", "timeout", "-o", "1800000")
    device._command("shell", "power-shell", "wakeup")
    config = instance.current()
    try:
        width, height = (int(config["hw.lcd.single." + k]) for k in ("width", "height"))
    except (KeyError, TypeError, ValueError):
        raise Failure("INVALID_SCREEN", "Cannot determine the phone dimensions.", 3) from None
    require(320 <= width <= 8192 and 480 <= height <= 16384, "phone dimensions")
    device._command(
        "shell", "uitest", "uiInput", "swipe", width // 2, height * 7 // 8, width // 2, height // 5, 3400
    )
    # The shell tool acknowledges injection before the launcher finishes the gesture.
    time.sleep(2)


def _drive(device, steps):
    report = {"steps": [], "assertions": 0}
    try:
        for step in steps:
            op = step["op"]
            device.interact(op, step["args"])
            report["steps"].append(op)
            report["assertions"] += int(op in ("ui.check", "ui.wait"))
    except Failure as exc:
        raise Failure(exc.code, str(exc), exc.exit_code, report=report) from None
    return report


def _mobile(device, spec, report, files, source, built):
    debug_split = None
    if spec.get("debug"):
        from . import harmony_debug

        with stage("debug"):
            if spec.get("suite"):
                from .harmony_points import split_point

                point = split_point(source, Path(built["hap"]), built["sha256"])
                pid, _ = harmony_debug.start(device, spec["ability"])

                def debug_split():
                    return harmony_debug.split(device, pid, point)
            else:
                evidence = harmony_debug.launch(device, spec["ability"])
                files["debug.json"] = encode(evidence).encode()
                report["debug"] = cloud_jobs.debug_summary(evidence)
    else:
        device.launch(spec["ability"])
    report["launched"] = True
    if spec.get("suite"):
        from . import cloud_cutleaf

        cloud_cutleaf.harmony(
            device,
            report,
            files,
            lambda steps: _drive(device, steps),
            debug_split=debug_split,
            suite=spec["suite"],
        )
    else:
        if spec.get("steps"):
            with stage("flow"):
                flow = _drive(device, spec["steps"])
            report["flow"] = {"steps": len(flow["steps"]), "assertions": flow["assertions"]}
        with stage("flow"):
            files["screen.png"] = device.screen()[0]


def _run(root, spec, config, work):
    paths = config["tools"]
    report = {"phase": "completed", "builder": "hvigor", "bundle": spec["package"]}
    files = {}
    stage = "build"
    try:
        # Hvigor cannot build under hidden directories. Never execute from the operator's project.
        source = root / spec["subdir"]
        require(source.is_dir() and source.resolve().is_relative_to(root), "Stage root")
        built = harmony_tools.build(
            source, module=spec["module"], install_deps=spec["installDeps"], progress=progress
        )
        if built["bundle"] != spec["package"]:
            raise Failure("BUNDLE_MISMATCH", "The built module has a different bundle.", 1)
        if built["variant"] == "unsigned" and not config["unsigned"]:
            raise Failure("UNSIGNED_HAP", "Unsigned test builds need a local operator opt-in.", 3)
        report.update(hapSha256=built["sha256"], variant=built["variant"])
        stage = "device"
        progress(stage)
        with device_slot(), _connector(paths["hdc"], work):
            harmony_emulator.create(paths, "phone", config["version"], Path(config["imageRoot"]))
            instance = harmony_emulator.Managed(paths)
            try:
                with boot_slot():
                    instance.start(config["window"])
                    device = Device("@managed", spec["package"])
                    _ready(device, instance)
                stage = "install"
                progress(stage)
                device.install(
                    built["hap"], allow_unsigned_emulator=config["unsigned"], expected_sha256=built["sha256"]
                )
                stage = "debug" if spec.get("debug") else "launch"
                progress(stage)
                _mobile(device, spec, report, files, source, built)
            finally:
                try:
                    progress("cleanup")
                    stopped = instance.stop()
                    require(stopped["state"] == "stopped", "released simulator")
                except (Failure, OSError, subprocess.SubprocessError) as exc:
                    raise Failure(
                        "STOP_INCOMPLETE", "Check the local HarmonyOS ownership record.", 3, stage="cleanup"
                    ) from exc
                report["released"] = True
                # Neither the emulator tools nor the service retain this instance.
                # Its complete instancePath is inside our new temporary directory.
                instance.file.unlink()
        return report, files
    except Failure as exc:
        exc.details.setdefault("stage", stage)
        raise


def run_harmony(root, spec, job):
    config = settings()
    paths = config["tools"]
    if (
        not all(paths.get(k) for k in ("sdk", "hdc", "emulator", "hvigorw"))
        or spec["installDeps"]
        and not paths.get("ohpm")
    ):
        raise Failure("TOOL_MISSING", "Install the HarmonyOS SDK, HDC and build tools.", 3)
    if not config["imageRoot"]:
        raise Failure("IMAGE_MISSING", "Set SIMHARBOR_HARMONY_IMAGE_ROOT on the worker.", 3)
    if not config["window"] and not harmony_emulator.capabilities(paths["emulator"])["headless"]:
        raise Failure("WINDOW_REQUIRED", "Enable a local emulator window for this CLI version.", 3)
    work = Path(tempfile.mkdtemp(prefix=f"sh-hm-{job['jobId'][:12]}-", dir="/tmp")).resolve()
    try:
        with _environment(config, work):
            return _run(root, spec, config, work)
    finally:
        if not (work / "harmony/emulator.json").exists():
            shutil.rmtree(work)
