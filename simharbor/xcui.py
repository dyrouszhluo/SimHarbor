"""Keep one test runner hot per simulator. No accessibility or screen recording permission on the Mac."""

import contextlib
import hmac
import plistlib
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path

from .common import atomic, encode, mkdir, parse_json, run, stop_process
from .devices import path_for
from .errors import Failure
from .runtime import installed

PROJECT = Path(__file__).parent / "Bridge" / "Bridge.xcodeproj"


class XCTest:
    def __init__(self, state):
        self.process = None
        self.channel = None
        self.bundle = installed(state)["bundleId"]
        self.pid = installed(state).get("pid")
        self.root = mkdir(path_for(state["name"]) / "xcui")
        self.udid = state["udid"]
        self.pending = False

    def start(self):
        derived = self.root / "derived"
        run(
            [
                "xcodebuild",
                "build-for-testing",
                "-project",
                PROJECT,
                "-scheme",
                "HarborBridge",
                "-sdk",
                "iphonesimulator",
                "-destination",
                "generic/platform=iOS Simulator",
                "-derivedDataPath",
                derived,
                "CODE_SIGNING_ALLOWED=NO",
            ],
            timeout=240,
            log=self.root / "build.log",
        )
        plans = list((derived / "Build/Products").glob("HarborBridge*.xctestrun"))
        if len(plans) != 1:
            raise Failure(
                "BRIDGE_PLAN",
                "Expected one HarborBridge XCTest plan. Recreate the sandbox after Xcode changes.",
                3,
            )
        plan = plistlib.loads(plans[0].read_bytes())
        if not plan.get("Bridge", {}).get("UseUITargetAppProvidedByTests"):
            raise Failure("BRIDGE_PLAN", "Xcode did not produce a standalone UI test plan.", 3)
        token = secrets.token_hex(32)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(3)
            listener.settimeout(0.3)
            plan["Bridge"].setdefault("EnvironmentVariables", {}).update(
                HARBOR_TOKEN=token, HARBOR_PORT=str(listener.getsockname()[1]), HARBOR_BUNDLE=self.bundle
            )
            path = plans[0].with_name("Active.xctestrun")
            atomic(path, plistlib.dumps(plan))
            try:
                result = self.root / "runner.xcresult"
                if result.exists():
                    shutil.rmtree(result)
                with (self.root / "runner.log").open("wb") as log:
                    self.process = subprocess.Popen(
                        [
                            "xcodebuild",
                            "test-without-building",
                            "-xctestrun",
                            str(path),
                            "-destination",
                            f"platform=iOS Simulator,id={self.udid}",
                            "-parallel-testing-enabled",
                            "NO",
                            "-resultBundlePath",
                            str(result),
                        ],
                        cwd=self.root,
                        start_new_session=True,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                    )
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline and self.process.poll() is None:
                    try:
                        peer, _ = listener.accept()
                    except socket.timeout:
                        continue
                    try:
                        peer.settimeout(1)
                        handshake = peer.recv(65, socket.MSG_WAITALL)
                        if hmac.compare_digest(handshake, (token + "\n").encode()):
                            peer.settimeout(0.15)
                            self.channel = peer
                            return
                    except OSError:
                        pass
                    peer.close()
                raise Failure("BRIDGE_START", "XCTest failed to connect.", 3, log=str(self.root / "runner.log"))
            finally:
                path.unlink(missing_ok=True)

    def close(self, failed=False):
        if self.channel:
            with contextlib.suppress(OSError):
                self.channel.sendall(b'{"action":"close"}\n')
            self.channel.close()
            self.channel = None
        if self.process:
            try:
                self.process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                stop_process(self.process)
            self.process = None
        if failed:
            with contextlib.suppress(OSError):
                shutil.copyfile(self.root / "runner.log", self.root / "last-failure.log")

    def _receive(self, check_pause):
        buf = bytearray()
        deadline = time.monotonic() + 30
        while len(buf) < 1024 * 1024 and time.monotonic() < deadline:
            try:
                part = self.channel.recv(65536)
            except socket.timeout:
                check_pause()
                continue
            if not part:
                break
            buf.extend(part)
            if buf.endswith(b"\n"):
                self.pending = False
                return parse_json(buf)
        raise Failure("UI_NO_RECEIPT", "XCTest lost contact. Observe before retrying.", 4, written="unknown")

    def execute(self, request, check_pause):
        if not self.channel:
            self.start()
        if self.pending:  # A breakpoint interrupted the previous wait. Consume its receipt exactly once.
            self._receive(check_pause)
        self.channel.sendall((encode(request) + "\n").encode())
        self.pending = True
        reply = self._receive(check_pause)
        if not reply.get("ok"):
            code = reply.get("code", "UI_ERROR")
            uncertain = code == "UI_ACTION_UNCONFIRMED"
            raise Failure(
                code,
                f"XCTest could not complete {request['action']}. Read the current UI tree.",
                4 if uncertain else (3 if code in ("APP_NOT_FOREGROUND", "UI_UNAVAILABLE") else 1),
                written="unknown" if uncertain else "none",
            )
        return reply
