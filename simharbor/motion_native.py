"""Disposable native hosts for the system-motion experiment. Never attach to a user's running phone."""

import contextlib
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import cloud_harmony, harmony_emulator, harmony_tools, harmony_watch, mobile_tools, motion_compare
from .common import encode, home, parse_json
from .errors import Failure, require
from .template_copy import copy_template
from .trio_runner import local_home
from .workspace_native import boot_slot, device_slot

ROOT = Path(__file__).resolve().parents[1]
BOX = "motion-reference"
HARMONY = "dev.simharbor.motionlab"
PLAYBACK = "SimHarborMotion.json"
EXCLUDE = (".DS_Store", "build", ".gradle", ".hvigor", "oh_modules", "oh-package-lock.json5", "local.properties")


def _harbor(*args):
    result = subprocess.run([ROOT / "harbor", *args], cwd=ROOT, capture_output=True)
    reply = parse_json(result.stdout)
    if not reply["ok"]:
        error = reply["error"]
        raise Failure(error["code"], error["message"], result.returncode or 3)
    require(not result.returncode, "successful harbor operation")
    return reply["data"]


@contextlib.contextmanager
def _screen(device, destination, *, rgb=None):
    """The second, optional pass records only after the demo has covered the editor."""
    if rgb is not None:
        from .android_device import Device
        from .android_screen import AndroidCapture

        require(device.platform == "android" and destination is None, "separate Android RGB pass")
        capture = AndroidCapture(Device(), rgb, 5, rgb=True)
        try:
            time.sleep(0.05)
            yield
            capture.stop()
        except BaseException:
            capture.cancel()
            raise
        return
    if destination is None:
        yield
        return
    from . import devices, motion_video, video

    with tempfile.TemporaryDirectory(dir=home()) as tmp:
        path = Path(tmp) / "capture.mp4"
        if device.platform == "ios":
            capture = video.Capture(devices.load(BOX), 18, destination=path, ignore_mask=True)
        elif device.platform == "android":
            from .android_device import Device
            from .android_screen import AndroidCapture

            capture = AndroidCapture(Device(), path, 18)
        elif device.window_binary:
            from .harmony_window import WindowCapture

            capture = WindowCapture(device.device, device.instance, device.window_binary, path)
        else:
            from .harmony_screen import HarmonyCapture

            capture = HarmonyCapture(device.device, path, 18)
        try:
            time.sleep(0.5)
            yield
            capture.stop()
        except BaseException:
            motion_video.ScreenSessions.cancel(capture)
            raise
        motion_video.prepare(path, destination)


def _targets(device, scene, screen):
    # The optional probe-only pass registers both targets before the trigger.
    # The video pass continues to measure pixels without using a replica probe.
    if scene == "paired-scroll" and screen is None:
        return [device.node, "lab-replay"]
    return [device.node]


class IOS:
    platform = "ios"
    node = "lab-sheet"
    screen_method = "simctl"
    paired_start = None

    def stop(self):
        # The cross-platform console needs the session binding after the
        # simulator has stopped. The enclosing context removes it on exit.
        _harbor("stop", BOX)

    def capture(self, scene, settle, *, screen=None, layers=False):
        def action(name, target=scene):
            _harbor("call", BOX, "runtime.perform", encode({"name": name, "args": {"scene": target}}))

        require(not layers or (scene == "paired-scroll" and screen is None), "separate iOS layer pass")
        if scene == "paired-scroll" and self.paired_start:
            # Separate the first scroll of a process from steady-state timing.
            # Neither preparation reads a system position or changes playback.
            _harbor("launch", BOX)
            time.sleep(1.45)
            if self.paired_start == "warm":
                action("prepareMotion", "system-scroll")
                action("animate", "system-scroll")
                time.sleep(0.5)
        action("prepareMotion")
        start = _harbor("watch", BOX, "start", "--targets", *_targets(self, scene, screen))
        key = start["recordingId"]
        try:
            with _screen(self, screen):
                if not layers:
                    action("animate")
                else:
                    _harbor("call", BOX, "runtime.perform", encode({"name": "animateLayerPair", "args": {}}))
                time.sleep(settle)
                if screen:
                    _harbor("call", BOX, "runtime.perform", encode({"name": "markMotionEnd", "args": {}}))
                    time.sleep(0.2)
        finally:
            _harbor("watch", BOX, "stop", "--recording-id", key)
        from . import devices

        return motion_compare.ios_recording(devices.load(BOX), key)

    def get_layers(self, key, path):
        # The system temporary root may use the /var symlink on macOS.
        # Files accepts only canonical paths outside the sandbox data.
        _harbor("files", BOX, "get", f"Documents/lab-{key}.json", path.parent.resolve() / path.name)

    def put(self, path):
        _harbor("files", BOX, "put", path, "Documents/" + PLAYBACK)


class Android:
    platform = "android"
    node = "lab-scroll"
    screen_method = "screenrecord"

    def capture(self, scene, settle, *, screen=None, rgb=None):
        def call(action, **opts):
            return _harbor("android", "touchrig", action, encode(opts))

        key = call("watch.start", targets=_targets(self, scene, screen))["recordingId"]
        try:
            time.sleep(0.2)
            with _screen(self, screen, rgb=rgb):
                call("runtime.perform", name="animate", args={"scene": scene})
                time.sleep(settle)
        finally:
            call("watch.stop", recordingId=key)
        from .android_device import Device

        return motion_compare.android_recording(Device(), key)

    def put(self, path):
        _harbor("android", "file", "put", path, "--name", PLAYBACK)


class Harmony:
    platform = "harmony"
    node = "lab-scroll"
    screen_method = "snapshot_display"
    window_binary = None
    component_timing = None

    def enable_component_video(self):
        from . import harmony_component

        self.screen_method = harmony_component.METHOD

    def __init__(self, device, instance):
        self.device = device
        self.instance = instance

    def enable_window_video(self):
        from . import harmony_window

        self.window_binary = harmony_window.build()
        self.screen_method = "ScreenCaptureKit"

    def capture(self, scene, settle, *, screen=None):
        from . import harmony_component

        def call(action, **opts):
            return harmony_watch.execute(self.device, "watch." + action, opts, allow_writes=True)

        key = call("start", targets=_targets(self, scene, screen))["recordingId"]
        self.component_timing = None
        with contextlib.ExitStack() as cleanup:
            component = None
            try:
                time.sleep(0.25)
                if screen and self.screen_method == harmony_component.METHOD:
                    require(scene == "paired-scroll", "paired component scene")
                    component = harmony_component.request(self.device, key)
                    cleanup.callback(harmony_component.clean, component, key)
                with _screen(self, None if component else screen):
                    call("animate", recordingId=key, scene=scene)
                    time.sleep(max(2, settle) if component else settle)
            finally:
                call("stop", recordingId=key)
            if component:
                self.component_timing = harmony_component.retrieve(component, key, screen)
        return motion_compare.harmony_recording(self.device, key)

    def put(self, path):
        probe = harmony_watch.HarmonyProbe(self.device)
        require(not probe.exists(PLAYBACK, 16384), "empty motion playback slot")
        probe.send(PLAYBACK, path)
        received = probe.shell("head", "-c", "16385", harmony_watch.BASE + PLAYBACK)
        require(received.strip() == path.read_text().strip(), "complete motion table")


@contextlib.contextmanager
def _ios(work):
    try:
        with boot_slot():
            _harbor("up", BOX, "-p", ROOT / "examples/Cutleaf/ios", "--run")
        yield IOS()
    finally:
        if (work / "instances" / BOX / "state.json").exists():
            _harbor("rm", BOX, "--discard")


@contextlib.contextmanager
def _android(work):
    for sub in ("Media", "android"):
        copy_template(ROOT / "examples/Cutleaf" / sub, work / "example" / sub, exclude=EXCLUDE)
    try:
        with boot_slot():
            _harbor(
                "android",
                "up",
                "-p",
                work / "example/android",
                "--package",
                "dev.simharbor.cutleaf",
                "--touchrig",
                "--compact",
            )
        apk = _harbor("android", "build", *(["--offline"] if mobile_tools.maven().is_dir() else []))
        _harbor("android", "install", "--apk", apk["apk"])
        _harbor("android", "launch")
        yield Android()
    finally:
        if (work / "android/device.json").exists():
            _harbor("android", "down")


@contextlib.contextmanager
def _harmony(work, window, unsigned, compact=False):
    cfg = cloud_harmony.settings()
    paths = cfg["tools"]
    if not cfg["imageRoot"] or not all(paths.get(k) for k in ("emulator", "hdc", "hvigorw", "ohpm", "sdk")):
        raise Failure("TOOL_MISSING", "Prepare the HarmonyOS phone image and developer tools.", 3)
    if not window and not harmony_emulator.capabilities(paths["emulator"])["headless"]:
        raise Failure("WINDOW_REQUIRED", "This emulator needs --allow-harmony-window.", 3)
    for sub in ("providers/harmony-watch", "examples/MotionLab/harmony"):
        copy_template(ROOT / sub, work / "source" / sub, exclude=EXCLUDE)
    with cloud_harmony._environment(cfg, work):
        built = harmony_tools.build(work / "source/examples/MotionLab/harmony", install_deps=True)
        require(built["bundle"] == HARMONY, "MotionLab test bundle")
        if built["variant"] == "unsigned" and not unsigned:
            raise Failure("UNSIGNED_HAP", "Set --allow-unsigned-emulator for this disposable test phone.", 3)
        with cloud_harmony._connector(paths["hdc"], work):
            harmony_emulator.create(paths, "phone", cfg["version"], Path(cfg["imageRoot"]), compact=compact)
            instance = harmony_emulator.Managed(paths)
            try:
                with boot_slot():
                    instance.start(window)
                    device = cloud_harmony.Device("@managed", HARMONY)
                    cloud_harmony._ready(device, instance)
                device.install(built["hap"], allow_unsigned_emulator=unsigned, expected_sha256=built["sha256"])
                device.launch()
                time.sleep(2)
                if compact:
                    # Some emulator releases exit successfully even when a
                    # custom screen cannot be configured. Confirm actual pixels.
                    device._foreground()
                    _, info = device.screen()
                    require(
                        (info["width"], info["height"]) == harmony_emulator.COMPACT_PHONE[:2],
                        "720 x 1280 HarmonyOS display",
                    )
                yield Harmony(device, instance)
            finally:
                require(instance.stop()["state"] == "stopped", "released HarmonyOS emulator")
                instance.file.unlink()


@contextlib.contextmanager
def laboratory():
    """One device slot and one private home, including across sequential CI recordings."""
    # Keep the entire private home on cleanup failure so ownership proofs and
    # recovery commands remain available. The release archive can be read-only.
    work = Path(tempfile.mkdtemp(prefix="sh-motion-", dir="/tmp")).resolve()
    try:
        with local_home(work), device_slot():
            yield work
    finally:
        markers = ("instances/" + BOX, "android/device.json", "harmony/emulator.json")
        if any((work / path).exists() for path in markers):
            print(f"Check simulator cleanup in SIMHARBOR_HOME={work}", file=sys.stderr)
        else:
            shutil.rmtree(work)


def open_device(work, platform, *, window=False, unsigned=False, compact=False):
    require(platform in motion_compare.PLATFORMS and work == home(), "private motion lab and platform")
    require(not compact or platform == "harmony", "compact phone option for HarmonyOS")
    if platform == "ios":
        return _ios(work)
    if platform == "android":
        return _android(work)
    return _harmony(work, window, unsigned, compact)


@contextlib.contextmanager
def session(platform, *, window=False, unsigned=False, compact=False):
    with (
        laboratory() as work,
        open_device(work, platform, window=window, unsigned=unsigned, compact=compact) as device,
    ):
        yield device
