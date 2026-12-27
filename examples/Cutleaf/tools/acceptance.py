"""A small, host-owned acceptance suite for the finished Cutleaf demo."""

import copy
import json
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from simharbor import android, delivery, media_check, runtime
from simharbor.android_device import Device
from simharbor.common import home, locked, mkdir, now, write_json
from simharbor.errors import Failure, require
from simharbor.flows import validate_steps

SAMPLE = Path(__file__).resolve().parents[1]
BUNDLE = "dev.simharbor.cutleaf"
MOVIE = "Cutleaf.mp4"


def check_movie(path):
    return media_check.check(
        path,
        duration=3.75,
        ratio="1:1",
        audio=True,
        mono=True,
        motion=True,
        reference=SAMPLE / "Media/Coast.mp4",
        speed=2,
    )


def ios_stamp(box):
    with locked(box.name):
        state = box.state()
        require(state["installed"]["bundleId"] == BUNDLE, "Cutleaf installation")
        path = runtime.container(state, "data") / "Documents" / MOVIE
        try:
            stat = path.lstat()
            return stat.st_ino, stat.st_size, stat.st_mtime_ns
        except FileNotFoundError:
            return None


def android_stamp(device):
    return device.command("shell", "run-as", BUNDLE, "stat", "-c", "%i:%s:%Y", "files/" + MOVIE, check=False)


def require_android_export(device, previous):
    current = android_stamp(device)
    if not current or current == previous:
        raise Failure("STALE_MOVIE", "No new Android movie appeared.", 1)


class Acceptance:
    """Replay the frozen behaviors. The UI cannot choose files, expectations or a replacement app."""

    def __init__(self, ios, android_id=None, *, project=None):
        self.ios = ios
        self.android_id = android_id
        # Only the host chooses a different app build. Keep the reference movie
        # and both frozen acceptance scenarios in the trusted distribution.
        self.project = project or SAMPLE
        self._lock = threading.Lock()
        self._run = threading.Lock()
        self._state = {"phase": "idle", "platforms": {}}
        self.directory = None
        try:
            self.scenarios = json.loads((SAMPLE / "Tests/ios-task.json").read_bytes())["scenarios"]
            require(
                [case["name"] for case in self.scenarios] == ["timeline", "grade", "render"], "Cutleaf scenarios"
            )
            for case in self.scenarios:
                validate_steps(case["steps"], acceptance=True)
            if android_id:
                self.android_flow = (SAMPLE / "android/flow.json").read_bytes()
                validate_steps(json.loads(self.android_flow)["steps"], acceptance=True)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise Failure("INVALID_FIXTURE", "Restore the Cutleaf acceptance files and retry.", 3) from exc

    def status(self):
        with self._lock:
            return copy.deepcopy(self._state)

    def _update(self, platform, **data):
        with self._lock:
            self._state["platforms"][platform].update(data)

    def _ios(self, folder, tests):
        state = self.ios.state()
        require(Path(state["config"]["source"]).resolve() == self.project / "ios", "Cutleaf iOS project")
        if tests and state["config"]["kind"] == "xcode":
            self._update("ios", stage="XCTest")
            result = self.ios.call("test")
            self._update("ios", tests=result["tests"]["passedTests"])
        previous = ios_stamp(self.ios)
        count = 0
        for case in self.scenarios:
            self._update("ios", stage=case["name"].capitalize())
            steps = [{"op": "app.launch"}, *case["steps"]]
            report = self.ios.call("flow", {"steps": steps})
            count += report["assertions"]
            self._update("ios", assertions=count)
            if report["artifacts"].get("screenshot"):
                shutil.copyfile(report["artifacts"]["screenshot"], folder / (case["name"] + ".png"))
            write_json(folder / (case["name"] + ".json"), report)
        current = ios_stamp(self.ios)
        if not current or current == previous:
            raise Failure("STALE_MOVIE", "No new iOS movie appeared.", 1)
        return delivery.pull(self.ios, MOVIE, folder / MOVIE)

    def _android(self, folder, tests):
        with locked("android"):
            device = Device()
            require(
                device.state
                and device.state["avd"] == self.android_id
                and device.state["package"] == BUNDLE
                and Path(device.state["project"]) == self.project / "android",
                "bound Cutleaf emulator",
            )
            if tests:
                self._update("android", stage="JUnit")
                summary = android.build(device, test=True)["summary"]
                self._update("android", tests=summary["tests"] - summary["skipped"])
            self._update("android", stage="Edit and export")
            previous = android_stamp(device)
            flow = folder / "flow.json"
            flow.write_bytes(self.android_flow)
            report = android.verify(device, flow)
            write_json(folder / "render.json", report)
            shutil.copyfile(report["screen"]["path"], folder / "render.png")
            self._update("android", assertions=report["assertions"])
            require_android_export(device, previous)
            return android.artifact(device, out=folder / MOVIE, filename=MOVIE)

    def _evaluate(self, platform, tests):
        try:
            folder = mkdir(self.directory / platform)
            launch = self._ios if platform == "ios" else self._android
            artifact = launch(folder, tests)
            self._update(platform, stage="Decoding MP4")
            assessment = check_movie(folder / MOVIE)
            write_json(folder / "media.json", assessment)
            self._update(
                platform,
                phase="verified" if assessment["passed"] else "failed",
                stage="Media checked",
                sha256=artifact["sha256"],
                **assessment,
            )
        except Failure as exc:
            self._update(platform, phase="failed" if exc.exit_code == 1 else "blocked", error=exc.code)
            write_json(self.directory / (platform + "-error.json"), exc.public())
        except OSError:
            self._update(platform, phase="blocked", error="LOCAL_IO")

    def run(self, *, tests=False):
        if not media_check.available():
            raise Failure("TOOL_MISSING", "Set up FFmpeg and ffprobe using scripts/setup-media.", 3)
        if not self._run.acquire(blocking=False):
            raise Failure("BUSY", "Acceptance is already running.", 3)
        try:
            started = time.monotonic()
            evidence_id = uuid.uuid4().hex
            self.directory = mkdir(home() / "runs" / ("cutleaf-" + evidence_id))
            targets = ["ios", "android"] if self.android_id else ["ios"]
            with self._lock:
                self._state = {
                    "evidenceId": evidence_id,
                    "phase": "running",
                    "started": now(),
                    "platforms": {k: {"phase": "running", "stage": "Starting"} for k in targets},
                }
            with ThreadPoolExecutor(max_workers=len(targets)) as pool:
                jobs = [pool.submit(self._evaluate, k, tests) for k in targets]
                for j in jobs:
                    j.result()
            with self._lock:
                phases = {v["phase"] for v in self._state["platforms"].values()}
                self._state.update(
                    phase="blocked" if "blocked" in phases else "failed" if "failed" in phases else "verified",
                    durationMs=round((time.monotonic() - started) * 1000),
                )
            report = self.status()
            write_json(self.directory / "result.json", report)
            return report
        except BaseException:
            with self._lock:
                self._state.update(phase="blocked")
            raise
        finally:
            self._run.release()
