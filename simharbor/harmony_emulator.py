"""Optional DevEco emulator CLI for a single locally created instance per SimHarbor home."""

import os
import re
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path

from .common import home, mkdir, parse_json, run, write_json
from .errors import Failure, require
from .harmony_device import targets
from .harmony_tools import tools


def register(actions):
    emulator = actions.add_parser("emulator", help="Manage one SimHarbor-created DevEco emulator")
    commands = emulator.add_subparsers(dest="emulator_action", required=True)
    commands.add_parser("doctor", help="Check the local DevEco emulator tools and headless support")
    images_cmd = commands.add_parser("images", help="Query the official emulator image catalog")
    images_cmd.add_argument("--available", action="store_true", help="Also query releases not yet downloaded")
    download = commands.add_parser("download", help="Download one release to a fresh private image root")
    create = commands.add_parser("create", help="Create a new private instance from a downloaded release")
    for cmd in (create, download):
        cmd.add_argument("--device-type", default="phone")
        cmd.add_argument("--os-version", required=True, help="Exact osVersion from images")
    create.add_argument("--image-root", type=Path, help="Official offline image root containing system-image/")
    start = commands.add_parser("start", help="Boot only the private instance, headless by default")
    start.add_argument("--window", action="store_true", help="Explicitly permit a visible emulator window")
    commands.add_parser("status", help="Check the private instance and its HDC binding")
    commands.add_parser("stop", help="Stop only the private instance, keeping its data")


def blocked(message, **details):
    raise Failure("EMULATOR_BLOCKED", message, 3, phase="blocked", **details)


def listing(output):
    if output.strip() == "[Empty]":
        return []
    try:
        rows = parse_json(output)
    except Failure:
        blocked("The emulator CLI did not return JSON. Check local CLI support and licensing.")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        blocked("Unrecognized emulator CLI listing.")
    return rows


def flag(value):
    if type(value) is bool:
        return value
    if value in ("true", "false"):
        return value == "true"
    blocked("Missing or ambiguous emulator status.")


def images(paths, available=False):
    if paths["emulator"]:
        filters = [] if available else ["-downloaded", "true"]
        output = run([paths["emulator"], "-imageList", *filters], timeout=45)
    elif paths["devecocli"]:
        filters = ["--all"] if available else []
        output = run([paths["devecocli"], "emulator", "image", "list", *filters, "--format", "json"], timeout=45)
    else:
        blocked("Set HARMONY_EMULATOR or DEVECO_CLI to list downloaded images.")
    local = []
    for item in listing(output):
        fields = {k.replace(" ", "").lower(): v for k, v in item.items()}
        downloaded = flag(fields.get("downloaded"))
        if available or downloaded:
            local.append(
                {
                    "deviceType": fields.get("devicetype"),
                    "osVersion": fields.get("osversion"),
                    "releaseType": fields.get("releasetype"),
                    "downloaded": downloaded,
                }
            )
    return {"images": local}


def capabilities(executable):
    help_text = run([executable, "-help"], timeout=15)
    return {
        "headless": bool(re.search(r"(?i)(?<!\w)-noWindow\b", help_text)),
        "create": "-create" in help_text.lower(),
        "start": "-start" in help_text.lower(),
    }


def inventory(emulator, instances=None, image_root=None):
    # 6.1 lists only the default location unless both overrides are repeated.
    args = [emulator, "-list", "-details"]
    if instances:
        args.extend(["-instancePath", instances])
    if image_root:
        args.extend(["-imageRoot", image_root])
    rows = listing(run(args, timeout=15))
    if any(not isinstance(row.get("name"), str) or not row.get("uuid") for row in rows):
        blocked("The emulator listing lacks names or UUIDs.")
    return rows


def unique(rows, name):
    matches = [row for row in rows if row["name"] == name]
    if len(matches) != 1:
        blocked("Cannot uniquely identify the managed emulator by name.")
    return matches[0]


def private_root():
    return mkdir(mkdir(home()) / "harmony")


def check_release(device_type, version):
    require(re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,39}", device_type), "emulator product")
    require(re.fullmatch(r"HarmonyOS \d+(?:\.\d+){1,3}(?:\(\d+\))?", version), "release OS version")


def require_listed(paths, device_type, version, *, available=False):
    if not any(
        item["deviceType"] == device_type
        and item["osVersion"] == version
        and str(item["releaseType"]).lower() == "release"
        for item in images(paths, available)["images"]
    ):
        blocked("No matching release in the official image list. Check the device type, version and location.")


def check_image_root(root, device_type):
    # Only inspect the layout here. Huawei's emulator validates its signed system images.
    tree = root / "system-image"
    for folder in tree.glob(f"*/{device_type}_*"):
        if (
            folder.is_dir()
            and folder.resolve().is_relative_to(root)
            and any(
                file.is_file() and not file.is_symlink() and file.stat().st_size > 0 for file in folder.iterdir()
            )
        ):
            return
    blocked(
        "No local image for the selected device type. Check system-image under the image root.",
        imageRoot=str(root),
    )


def download(paths, device_type, version):
    check_release(device_type, version)
    require_listed(paths, device_type, version, available=True)
    folder = mkdir(private_root() / "images") / secrets.token_hex(10)
    folder.mkdir(mode=0o700)
    root = mkdir(folder / "sdk")
    log = folder / "download.log"
    run(
        [paths["emulator"], "-install", "-deviceType", device_type, "-osVersion", version, "-imageRoot", root],
        log=log,
        timeout=7200,
    )
    check_image_root(root, device_type)
    return {"imageRoot": str(root), "deviceType": device_type, "osVersion": version, "log": str(log)}


def create(paths, device_type, version, image_root=None):
    check_release(device_type, version)
    root = private_root()
    record = root / "emulator.json"
    if record.exists() or record.is_symlink():
        blocked("An emulator record already exists. Use a separate SIMHARBOR_HOME for another instance.")
    emulator = paths["emulator"]
    if not capabilities(emulator)["create"]:
        blocked("This Emulator version does not advertise -create.")
    if image_root:
        image_root = image_root.expanduser().resolve()
        check_image_root(image_root, device_type)
    else:
        require_listed(paths, device_type, version)
    before = inventory(emulator)
    name = "Harbor" + secrets.token_hex(8)
    if any(row["name"] == name for row in before):
        blocked("Generated emulator name already exists.")
    directory = root / name
    directory.mkdir(mode=0o700)
    destination = mkdir(directory / "instances")
    log = directory / "create.log"
    run(
        [
            emulator,
            "-create",
            name,
            "-deviceType",
            device_type,
            "-osVersion",
            version,
            "-instancePath",
            destination,
            *(["-imageRoot", image_root] if image_root else []),
        ],
        log=log,
        timeout=180,
    )
    current = unique(inventory(emulator, destination, image_root), name)
    uuid = current["uuid"]
    if (
        not isinstance(uuid, str)
        or current.get("deviceType") != device_type
        or (
            current.get("instancePath")
            and not Path(current["instancePath"]).resolve().is_relative_to(destination)
        )
        or any(row["uuid"] == uuid for row in before)
        or flag(current.get("isRunning"))
        or not any(destination.iterdir())
    ):
        blocked("No new, stopped private instance could be verified.", log=str(log))
    state = {
        "name": name,
        "uuid": uuid,
        "deviceType": device_type,
        "osVersion": version,
        "emulator": str(Path(emulator).resolve()),
        "port": None,
        "imageRoot": str(image_root) if image_root else None,
    }
    write_json(directory / ".owner", state)
    write_json(record, state)
    return {"name": name, "state": "created", "deviceType": device_type, "osVersion": version, "log": str(log)}


class Managed:
    def __init__(self, paths):
        self.paths = paths
        self.tool = paths["emulator"]
        self.file = private_root() / "emulator.json"
        if not self.file.is_file() or self.file.is_symlink():
            blocked("Create a SimHarbor emulator in this home first.")
        state = parse_json(self.file.read_bytes())
        if (
            not isinstance(state, dict)
            or set(state) != {"name", "uuid", "deviceType", "osVersion", "emulator", "port", "imageRoot"}
            or not re.fullmatch(r"Harbor[0-9a-f]{16}", str(state.get("name")))
            or not isinstance(state.get("uuid"), str)
        ):
            blocked("Invalid emulator record.")
        self.name = state["name"]
        self.directory = self.file.parent / self.name
        self.instances = self.directory / "instances"
        self.state = state
        marker = self.directory / ".owner"
        if (
            not self.tool
            or state.get("emulator") != str(Path(self.tool).resolve())
            or self.directory.is_symlink()
            or self.instances.is_symlink()
            or not self.instances.is_dir()
            or not any(self.instances.iterdir())
            or marker.is_symlink()
            or not marker.is_file()
            or parse_json(marker.read_bytes()) != {**state, "port": None}
        ):
            blocked("The local owner marker, instance directory or Emulator tool changed.")
        port = state.get("port")
        if port is not None and (type(port) is not int or not 10000 <= port <= 16555):
            blocked("Invalid local emulator port.")

    def current(self):
        item = unique(inventory(self.tool, self.instances, self.state["imageRoot"]), self.name)
        if item["uuid"] != self.state["uuid"] or item.get("deviceType") != self.state["deviceType"]:
            blocked("The selected instance identity changed.")
        if item.get("instancePath"):
            location = Path(item["instancePath"]).resolve()
            if not location.is_relative_to(self.instances):
                blocked("The named instance is outside this SimHarbor home.")
        if self.state["imageRoot"] and item.get("imageRoot"):
            if str(Path(item["imageRoot"]).resolve()) != self.state["imageRoot"]:
                blocked("The managed instance image root changed.")
        return item

    def serial(self, item):
        port = self.state["port"]
        if port is None:
            blocked("This home has not started the selected instance.")
        expected = f"127.0.0.1:{port}"
        candidates = [str(item[k]) for k in ("serial", "serialNumber") if item.get(k)]
        for key in ("hdcPort", "hdcport", "hw.hdc.port"):
            if item.get(key) and item.get(key) != "notset":
                candidates.append(f"127.0.0.1:{item[key]}")
        if not candidates and self.paths["devecocli"]:
            table = run([self.paths["devecocli"], "emulator", "list"], timeout=15)
            matches = 0
            for line in table.splitlines():
                fields = line.replace("|", " ").replace("│", " ").split()
                if fields and fields[0] == self.name:
                    matches += 1
                    candidates.extend(word for word in fields if ":" in word)
            if matches != 1:
                blocked("No unique serial for this emulator in DevEco CLI.")
        if not candidates and item.get("hw.hdc.port") == "notset" and self._owns_listener():
            candidates.append(expected)
        if not candidates or set(candidates) != {expected}:
            blocked("Could not verify the managed instance's loopback HDC port. Check emulator list details.")
        return expected

    def _launch_args(self, window):
        args = [
            self.tool,
            "-start",
            self.name,
            "-instancePath",
            self.instances,
            "-hdcport",
            str(self.state["port"]),
        ]
        if self.state["imageRoot"]:
            args.extend(["-imageRoot", self.state["imageRoot"]])
        if not window:
            args.append("-noWindow")
        return args

    def _owns_listener(self):
        """Some 6.1 builds always report 'notset'. Verify our exact process and its live socket on macOS."""
        record = self.directory / ".launcher"
        if not Path("/usr/sbin/lsof").is_file() or record.is_symlink() or not record.is_file():
            return False
        launch = parse_json(record.read_bytes())
        if not isinstance(launch, dict) or type(launch.get("window")) is not bool:
            return False
        pid = launch.get("pid")
        if type(pid) is not int or not 1 < pid < 2**31:
            return False
        current = run(["/bin/ps", "-ww", "-p", pid, "-o", "uid=,command="], timeout=4, check=False)
        args = " ".join(map(str, self._launch_args(launch["window"])))
        if not current or current.split(maxsplit=1) != [str(os.getuid()), args]:
            return False
        port = self.state["port"]
        output = run(
            ["/usr/sbin/lsof", "-nP", "-a", "-p", pid, f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpn"],
            timeout=4,
            check=False,
        )
        return bool(output and re.fullmatch(rf"p{pid}\nf\d+\nn127\.0\.0\.1:{port}", output))

    def status(self, *, connect=False):
        item = self.current()
        result = {"name": self.name, "state": "stopped", "target": None}
        if flag(item.get("isRunning")):
            serial = self.serial(item)
            matches = [d for d in targets(self.paths["hdc"]) if d["target"] == serial]
            # Only at start, and only after proving that our own launcher owns the loopback listener.
            if connect and not matches and self._owns_listener():
                run([self.paths["hdc"], "tconn", serial], timeout=10, check=False)
                matches = [d for d in targets(self.paths["hdc"]) if d["target"] == serial]
            if len(matches) != 1 or matches[0]["state"] != "Connected" or matches[0]["transport"] != "TCP":
                blocked("The managed emulator has no unique authorized TCP target.")
            result.update(state="running", target=serial)
        return result

    def start(self, window):
        capability = capabilities(self.tool)
        if not capability["start"] or not window and not capability["headless"]:
            blocked("Headless start requires explicit -noWindow support. Use --window only to permit a window.")
        if flag(self.current().get("isRunning")):
            blocked("The managed emulator is already running. Check its status.")
        if not self.paths["hdc"]:
            blocked("Set HDC before starting an emulator.")
        occupied = {d["target"] for d in targets(self.paths["hdc"])}
        for _ in range(32):
            port = 10000 + secrets.randbelow(6556)
            if f"127.0.0.1:{port}" in occupied:
                continue
            try:
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", port))
                break
            except OSError:
                continue
        else:
            blocked("No available local HDC port.")
        self.state["port"] = port
        write_json(self.file, self.state)
        if self.state["imageRoot"]:
            image_root = Path(self.state["imageRoot"])
            require(image_root.resolve() == image_root, "unchanged image root")
            check_image_root(image_root, self.state["deviceType"])
        args = self._launch_args(window)
        log = self.directory / ("start-" + secrets.token_hex(5) + ".log")
        # Some releases keep the simulator process attached to the launcher. Never signal an
        # unverified PID or send an answer to an interactive license prompt.
        env = {key: value for key, value in os.environ.items() if key not in ("SIMHARBOR_TOKEN", "SIMHARBOR_URL")}
        with log.open("xb") as out:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=env,
            )
        threading.Thread(target=proc.wait, daemon=True).start()
        write_json(self.directory / ".launcher", {"pid": proc.pid, "window": window})
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            if proc.poll() not in (None, 0):
                blocked("Emulator exited. Inspect the local log and check licenses.", log=str(log))
            if flag(self.current().get("isRunning")):
                try:
                    return {**self.status(connect=True), "window": window, "log": str(log)}
                except Failure as exc:
                    if exc.code != "EMULATOR_BLOCKED":
                        raise
            time.sleep(1)
        blocked(
            "Could not confirm a running instance and HDC binding. Check status before retrying.", log=str(log)
        )

    def stop(self):
        item = self.current()
        if not flag(item.get("isRunning")):
            return {"name": self.name, "state": "stopped"}
        self.serial(item)
        run([self.tool, "-stop", self.name, "-instancePath", self.instances], timeout=45)
        deadline = time.monotonic() + 30
        while flag(self.current().get("isRunning")):
            if time.monotonic() >= deadline:
                blocked("The instance has not confirmed shutdown.")
            time.sleep(0.5)
        return {"name": self.name, "state": "stopped"}


def handle(args):
    paths = tools()
    if args.emulator_action == "images":
        return images(paths, args.available)
    if not paths["emulator"]:
        blocked("No local DevEco Emulator. Set HARMONY_EMULATOR to the official executable.")
    if args.emulator_action == "doctor":
        return {
            "emulator": paths["emulator"],
            "devecocli": paths["devecocli"],
            "hdc": paths["hdc"],
            **capabilities(paths["emulator"]),
        }
    if args.emulator_action == "download":
        return download(paths, args.device_type, args.os_version)
    if args.emulator_action == "create":
        return create(paths, args.device_type, args.os_version, args.image_root)
    device = Managed(paths)
    if args.emulator_action == "start":
        return device.start(args.window)
    if args.emulator_action == "stop":
        return device.stop()
    return device.status()
