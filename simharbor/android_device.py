"""Headless Android host. One owned AVD and a private adb server per SIMHARBOR_HOME."""

import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path

from . import mobile_tools
from .common import home, mkdir, parse_json, run, tail, write_json
from .errors import Failure, require

GRADLE_VERSION = "8.11.1"
PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
AVD = re.compile(r"harbor_[0-9a-f]{16}")
MODULE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


def tools():
    root = mobile_tools.directory() / "android"
    sdk = Path(os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT") or root / "sdk").resolve()
    jdk = Path(os.getenv("JAVA_HOME") or root / "jdk/Contents/Home").resolve()
    gradle = root / f"gradle-{GRADLE_VERSION}/bin/gradle"
    if not gradle.exists():
        gradle = Path(shutil.which("gradle") or gradle)
    avdmanager = sdk / "cmdline-tools/19.0/bin/avdmanager"
    if not avdmanager.exists():
        avdmanager = sdk / "cmdline-tools/latest/bin/avdmanager"
    abi = "arm64-v8a" if platform.machine() in ("arm64", "aarch64") else "x86_64"
    return {
        "sdk": sdk,
        "jdk": jdk,
        "java": jdk / "bin/java",
        "javac": jdk / "bin/javac",
        "gradle": gradle,
        "avdmanager": avdmanager,
        "emulator": sdk / "emulator/emulator",
        "adb": sdk / "platform-tools/adb",
        "aapt": sdk / "build-tools/34.0.0/aapt",
        "platform": sdk / "platforms/android-35/android.jar",
        "image": sdk / "system-images/android-35/default" / abi / "system.img",
    }


def doctor():
    paths = tools()
    missing = [
        k for k, p in paths.items() if not os.access(p, os.R_OK if k in ("platform", "image") else os.X_OK)
    ]
    versions = {}
    for name in ("avdmanager", "emulator", "adb", "platform", "aapt", "image"):
        base = paths[name].parent
        props = (base.parent if name == "avdmanager" else base) / "source.properties"
        if props.is_file():
            for line in props.read_text().splitlines():
                if line.startswith("Pkg.Revision="):
                    versions[name] = line.partition("=")[2]
    release = paths["jdk"] / "release"
    if release.is_file():
        version = re.search(r'^JAVA_VERSION="([^"]+)"', release.read_text(), re.M)
        if version:
            versions["jdk"] = version[1]
            if not version[1].split(".")[0].isdigit() or int(version[1].split(".")[0]) < 17:
                missing.append("JDK 17+")
    if not {"gradle", "java", "javac", "JDK 17+"}.intersection(missing):
        env = {"JAVA_HOME": str(paths["jdk"]), "GRADLE_USER_HOME": mobile_tools.gradle_home()}
        try:
            report = run(
                [paths["gradle"], "--offline", "--no-scan", "--version"], env=env, check=False, timeout=15
            )
        except (Failure, OSError):
            report = None
        version = re.search(r"^Gradle ([^\s]+)$", report or "", re.M)
        versions["gradle"] = version[1] if version else "unknown"
        if versions["gradle"] != GRADLE_VERSION:
            missing.append(f"Gradle {GRADLE_VERSION}")
    source = "PATH"
    if paths["gradle"] == mobile_tools.directory() / f"android/gradle-{GRADLE_VERSION}/bin/gradle":
        source = "repository" if mobile_tools.directory() == mobile_tools.DEFAULT else "external"
    return {
        "ready": not missing,
        "apkReady": not set(missing).difference({"gradle", f"Gradle {GRADLE_VERSION}", "javac", "platform"}),
        "gradleSource": None if "gradle" in missing else source,
        "versions": versions,
        "cutleafOffline": mobile_tools.maven().is_dir(),
        "missing": missing,
        "paths": {k: str(v) for k, v in paths.items()},
        "setup": "scripts/android-setup",
        "systemImage": "system-images;android-35;default;" + paths["image"].parent.name,
    }


def free_ports(lease=None):
    """Probe TCP listeners and optionally reserve the pair across concurrent AVD launches.

    The emulator must bind both TCP ports itself. SimHarbor launchers hold a
    separate loopback UDP socket on the console number until the AVD is ready.
    A kernel-owned lease spans independent data homes and disappears on exit.
    """
    for port in range(5680, 5585, -2):
        try:
            with socket.socket() as a, socket.socket() as b, socket.socket() as c:
                a.bind(("127.0.0.1", port))
                b.bind(("127.0.0.1", port + 1))
                c.bind(("127.0.0.1", 0))
                server_port = c.getsockname()[1]
                if server_port > 1024 and server_port != 5037:
                    if lease is not None:
                        lease.bind(("127.0.0.1", port))
                    return port, server_port
        except OSError:
            continue
    raise Failure("NO_PORT", "No free Android console and adb port pair.", 3)


def process_matches(pid, pattern):
    """False means confirmed absent. Never treat a live, unfamiliar PID as stopped."""
    if pid is None:
        return False
    if type(pid) is not int or not 1 < pid < 2**31:
        raise Failure("INVALID_STATE", "Invalid registered Android PID.")
    output = run(["ps", "-ww", "-p", pid, "-o", "uid=,state=,command="], check=False)
    if not output:
        try:
            os.kill(pid, 0)  # Existence probe, never sends a signal.
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        raise Failure("PROCESS_UNKNOWN", "Cannot confirm Android process exit. Instance data retained.", 3)
    parts = output.split(maxsplit=2)
    if len(parts) >= 2 and parts[1].startswith("Z"):
        return False
    if len(parts) != 3 or parts[0] != str(os.getuid()) or not re.fullmatch(pattern, parts[2]):
        raise Failure("UNOWNED_DEVICE", "Registered PID does not match the managed Android process.", 3)
    return True


def wait_for_exit(running, attempts, interval, message):
    """Only poll after a confirmed shutdown request. Never send a second stop."""
    uncertain = None
    for _ in range(attempts):
        time.sleep(interval)
        try:
            if not running():
                return
        except Failure as exc:
            # Under load ps can lose the command for several samples as the process
            # exits. Keep polling for absence within the original shutdown budget.
            if exc.code not in {"UNOWNED_DEVICE", "PROCESS_UNKNOWN"}:
                raise
            uncertain = uncertain or exc
    if uncertain:
        raise uncertain
    raise Failure("STOP_FAILED", message, 3)


class Device:
    def __init__(self, data_home=None):
        self.root = mkdir((data_home or home()) / "android")
        self.file = self.root / "device.json"
        self.paths = tools()
        self.state = {}
        if self.file.exists():
            state = parse_json(self.file.read_text())
            if not (
                isinstance(state, dict)
                and isinstance(state.get("avd"), str)
                and AVD.fullmatch(state["avd"])
                and isinstance(state.get("project"), str)
                and Path(state["project"]).is_absolute()
                and isinstance(state.get("module", "app"), str)
                and MODULE.fullmatch(state.get("module", "app"))
                and (
                    "apkDigest" not in state
                    or (isinstance(state["apkDigest"], str) and re.fullmatch("[0-9a-f]{64}", state["apkDigest"]))
                )
                and isinstance(state.get("tunnels", {}), dict)
                and type(state.get("touchrig", False)) is bool
                and type(state.get("compact", False)) is bool
                and isinstance(state.get("package"), str)
                and PACKAGE.fullmatch(state["package"])
                and type(state.get("port")) is int
                and state["port"] in range(5586, 5681, 2)
                and type(state.get("serverPort")) is int
                and 1024 < state["serverPort"] < 65536
                and state["serverPort"] not in (5037, state["port"], state["port"] + 1)
                and all(
                    type(state[k]) is int and 1 < state[k] < 2**31 for k in ("emulator", "server") if k in state
                )
            ):
                raise Failure("INVALID_STATE", "Invalid Android device record.")
            self.state = state
            if (
                self.base.is_symlink()
                or not self.base.is_dir()
                or (self.base / ".owner").is_symlink()
                or not (self.base / ".owner").is_file()
                or (self.base / ".owner").read_text() != state["avd"]
            ):
                raise Failure("UNOWNED_DEVICE", "Android directory does not match the device record.")

    @property
    def base(self):
        return self.root / self.state["avd"]

    @property
    def serial(self):
        return "emulator-" + str(self.state["port"])

    @property
    def env(self):
        user = self.base / ".android"
        return {
            "ANDROID_HOME": str(self.paths["sdk"]),
            "ANDROID_SDK_ROOT": str(self.paths["sdk"]),
            "JAVA_HOME": str(self.paths["jdk"]),
            "GRADLE_USER_HOME": mobile_tools.gradle_home(),
            "ANDROID_USER_HOME": str(user),
            "ANDROID_EMULATOR_HOME": str(user),
            "ANDROID_AVD_HOME": str(user / "avd"),
            "ANDROID_SDK_HOME": str(self.base),
            "HOME": str(self.base),
            "ANDROID_ADB_SERVER_PORT": str(self.state["serverPort"]),
            "ADB_SERVER_SOCKET": "tcp:127.0.0.1:" + str(self.state["serverPort"]),
            "ADB_LOCAL_TRANSPORT_MAX_PORT": "1",
            "ADB_MDNS_AUTO_CONNECT": "0",
            "ANDROID_SERIAL": self.serial,
        }

    def create(self, project, package, *, module="app", apk_digest=None, compact=False):
        require(PACKAGE.fullmatch(package), "package")
        require(type(compact) is bool, "compact display")
        require(MODULE.fullmatch(module), "module")
        path = Path(project).expanduser().resolve()
        if apk_digest is None:
            require(
                any((path / module / f"build.gradle{ext}").is_file() for ext in ("", ".kts"))
                and (path / module).resolve().parent == path,
                "Gradle application module",
            )
        else:
            require(module == "app" and re.fullmatch("[0-9a-f]{64}", apk_digest), "APK binding")
        if self.state:
            if (
                self.state["project"] != str(path)
                or self.state["package"] != package
                or self.state.get("module", "app") != module
                or self.state.get("apkDigest") != apk_digest
                or self.state.get("compact", False) != compact
            ):
                raise Failure(
                    "ALREADY_EXISTS", "Different Android project, APK or display. Use another SIMHARBOR_HOME."
                )
            return
        report = doctor()
        if not report["apkReady" if apk_digest else "ready"]:
            raise Failure("TOOL_MISSING", "Run scripts/android-setup first.", 3, missing=report["missing"])
        port, server = free_ports()
        state = {
            "avd": "harbor_" + secrets.token_hex(8),
            "project": str(path),
            "package": package,
            "port": port,
            "serverPort": server,
        }
        if apk_digest:
            state["apkDigest"] = apk_digest
        elif module != "app":
            state["module"] = module
        if compact:
            state["compact"] = True
        base = self.root / state["avd"]
        base.mkdir(mode=0o700)
        self.state = state
        try:
            (base / ".owner").write_text(state["avd"])
            mkdir(Path(self.env["ANDROID_AVD_HOME"]))
            run(
                [
                    self.paths["avdmanager"],
                    "create",
                    "avd",
                    "-n",
                    self.state["avd"],
                    "-k",
                    report["systemImage"],
                    "-d",
                    "pixel_5",
                ],
                env=self.env,
                stdin=b"no\n",
                timeout=90,
            )
            config = Path(self.env["ANDROID_AVD_HOME"]) / (self.state["avd"] + ".avd") / "config.ini"
            settings = {
                # Similar logical viewport at mdpi for software-rendered timing experiments.
                "hw.lcd.width": "412" if compact else "1080",
                "hw.lcd.height": "892" if compact else "2340",
                "hw.lcd.density": "160" if compact else "420",
                "hw.keyboard": "yes",
                "hw.ramSize": "3072",
                "disk.dataPartition.size": "4G",
            }
            rows = [row for row in config.read_text().splitlines() if row.split("=")[0].strip() not in settings]
            config.write_text("\n".join(rows + [f"{k}={v}" for k, v in settings.items()]) + "\n")
            write_json(self.file, self.state)
        except BaseException:
            # No phone has been booted. Do not let a caller's finally block
            # re-create device.json for a rolled-back or unrelated AVD.
            self.state = {}
            shutil.rmtree(base)
            raise

    def spawn(self, key, command):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SIMHARBOR_", "ADB_", "ANDROID_"))}
        with (self.base / (key + ".log")).open("wb") as log:
            process = subprocess.Popen(
                command,
                env={**env, **self.env},
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        self.state[key] = process.pid
        write_json(self.file, self.state)
        return process

    def adb(self, *args, **opts):
        return run(
            [self.paths["adb"], "-P", self.state["serverPort"], "-s", self.serial, *args], env=self.env, **opts
        )

    def check(self):
        if not self.running() or not self.server_running():
            raise Failure(
                "NOT_RUNNING", "Managed Android emulator or adb server is offline. Run android boot.", 3
            )
        identity = self.adb("emu", "avd", "name", timeout=5, check=False)
        if (identity or "").splitlines()[:1] != [self.state["avd"]]:
            raise Failure("UNOWNED_DEVICE", "The emulator identity differs from the managed AVD.", 3)

    def command(self, *args, **opts):
        self.check()
        return self.adb(*args, **opts)

    def running(self):
        sdk = re.escape(str(self.paths["emulator"].parent))
        binary = sdk + r"/(?:emulator|qemu/[^/]+/qemu-system-[a-zA-Z0-9_-]+)"
        return process_matches(
            self.state.get("emulator"),
            binary + f" -avd {self.state['avd']} -port {self.state['port']} -no-window .*",
        )

    def server_running(self):
        return process_matches(
            self.state.get("server"),
            re.escape(str(self.paths["adb"]))
            + f" -P {self.state['serverPort']} --one-device {self.serial} server nodaemon",
        )

    def start_server(self, recover=False, *, lease=None):
        if recover:
            # Keep the console port and AVD identity. Do not contact an occupied server port.
            try:
                with socket.socket() as probe:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe.bind(("127.0.0.1", self.state["serverPort"]))
            except OSError as exc:
                raise Failure(
                    "ADB_PORT_BUSY", "The registered private adb port is unavailable. Retry later.", 3
                ) from exc
        else:
            self.state["port"], self.state["serverPort"] = free_ports(lease)
        self.state.pop("tunnels", None)
        server = self.spawn(
            "server",
            [
                self.paths["adb"],
                "-P",
                str(self.state["serverPort"]),
                "--one-device",
                self.serial,
                "server",
                "nodaemon",
            ],
        )
        time.sleep(0.4)
        if server.poll() is not None or not self.server_running():
            raise Failure("ADB_FAILED", "Cannot start private adb.", 3, detail=tail(self.base / "server.log"))
        if recover:
            self.check()

    def boot(self):
        if self.running():
            if not self.server_running():
                self.start_server(recover=True)
            # Give the emulator time to register with the replacement private adb server.
            for _ in range(20):
                if self.command("get-state", check=False, timeout=3) == "device":
                    break
                time.sleep(0.2)
            else:
                raise Failure("ADB_FAILED", "Emulator did not reconnect. Run android stop, then boot.", 3)
            return self.wait_for_boot()
        if self.server_running():
            # A previous launch exited. Its adb serial may now belong to a different pair.
            self.down()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as lease:
            self.start_server(lease=lease)
            emulator = self.spawn(
                "emulator",
                [
                    self.paths["emulator"],
                    "-avd",
                    self.state["avd"],
                    "-port",
                    str(self.state["port"]),
                    "-no-window",
                    "-no-audio",
                    "-no-snapshot",
                    "-no-boot-anim",
                    "-gpu",
                    "swiftshader",
                    "-camera-front",
                    "none",
                    "-camera-back",
                    "none",
                    "-no-metrics",
                ],
            )
            try:
                self.wait_for_boot(emulator)
            except Failure:
                # Stop only the direct child we launched. A misbound AVD cannot
                # be shut down via adb without risking the other device.
                if emulator.poll() is None:
                    emulator.terminate()
                raise

    def wait_for_boot(self, emulator=None):
        deadline = time.monotonic() + 180
        while (not emulator or emulator.poll() is None) and time.monotonic() < deadline:
            try:
                if self.command("shell", "getprop", "sys.boot_completed", timeout=5, check=False) == "1":
                    self.command("shell", "wm", "dismiss-keyguard")
                    return
            except Failure:
                if emulator is None:
                    raise
            time.sleep(2)
        raise Failure(
            "BOOT_FAILED",
            "Managed emulator did not finish booting.",
            3,
            log=str(self.base / "emulator.log"),
            detail=tail(self.base / "emulator.log", 1500),
        )

    def status(self):
        if not self.state:
            return {"state": "absent"}
        status = "stopped"
        if self.running():
            if not self.server_running():
                return {
                    **self.state,
                    "serial": self.serial,
                    "state": "adb-offline",
                    "recovery": "android boot or android stop",
                }
            self.check()
            status = (
                "booted" if self.adb("shell", "getprop", "sys.boot_completed", check=False) == "1" else "booting"
            )
        return {**self.state, "serial": self.serial, "state": status}

    def down(self, remove=False):
        if self.state:
            running = self.running()
            server = self.server_running()
            if running:
                if not server:
                    self.start_server(recover=True)
                if self.state.get("touchrig") is True:
                    from .android_touchrig import disconnect

                    disconnect(self)
                # Closing the transport can interrupt the reply. Require confirmed exit
                # of both processes instead of relying on the final adb response.
                self.command("emu", "kill", check=False)
                wait_for_exit(self.running, 60, 0.5, "AVD still running. Keeping instance data.")
            if self.server_running():
                self.adb("kill-server", check=False)
                wait_for_exit(
                    self.server_running, 40, 0.1, "Private adb is still running. Instance data retained."
                )
            if self.running():
                raise Failure("STOP_FAILED", "Emulator still running. Instance data retained.", 3)
            self.state.pop("emulator", None)
            self.state.pop("server", None)
            self.state.pop("tunnels", None)
            write_json(self.file, self.state)
            if remove:
                shutil.rmtree(self.base)
                self.file.unlink()
                self.state = {}
        return self.status()
