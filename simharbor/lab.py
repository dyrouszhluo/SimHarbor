"""Lifecycle and authenticated health checks for one local Cutleaf Docker deployment."""

import argparse
import contextlib
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import lab_snapshot, workspace_store
from .client import Client, private_url
from .common import encode, home, locked, mkdir, parse_json, write_json
from .errors import Failure, require
from .gateway import check_port

ROOT = Path(__file__).resolve().parents[1]


def directory():
    return mkdir(mkdir(home()) / "lab")


def link(state):
    require(uuid.UUID(hex=state["run"]).hex == state["run"], "lab launch id")
    return directory() / (state["run"] + ".url")


def config():
    file = directory() / "state.json"
    if not file.exists():
        return None
    state = parse_json(file.read_bytes())
    require(state["root"] == str(ROOT), "use the checkout that started this lab")
    return state


def process(pid):
    """Match a session leader and start time even across the shell's exec into Python."""
    if type(pid) is not int or pid <= 1:
        return None
    try:
        if os.getpgid(pid) != pid:
            return None
        data = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "lstart=", "-o", "command="],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
            env={**os.environ, "LC_ALL": "C"},
        ).stdout.strip()
    except ProcessLookupError:
        return None
    if data and any(str(ROOT / "scripts" / tool) + " " in data for tool in ("isolated", "cutleaf")):
        return " ".join(data.split()[:5])
    return None


def running(state):
    return bool(state and state["start"] and process(state["pid"]) == state["start"])


def probe(state):
    if not running(state):
        return {"phase": "stopped"}
    result = {"port": state["port"], "profile": state["profile"], "android": not state["iosOnly"]}
    if state.get("workspace"):
        ref = state["workspace"]
        with workspace_store.connect() as db:
            head = workspace_store.Workspace(ref["name"]).head(db)
        result["workspace"] = {**ref, "current": head == ref["revision"]}
    try:
        url = private_url(link(state))
        client = Client(url, timeout=3)
        require(client.port == state["port"], "lab port")
        features = parse_json(client._request("GET", "/local/features"))["data"]
        require(features.get("lab") and features["android"] == result["android"], "matching lab")
        require(bool(features.get("harmony")) == bool(state.get("harmony")), "matching HarmonyOS binding")
        if state.get("harmony"):
            result["harmony"] = True
    except (OSError, Failure, ValueError, KeyError):
        issued = link(state).is_file() and link(state).stat().st_size
        return {**result, "phase": "unreachable" if issued else "starting"}
    return {**result, "phase": "ready", "acceptance": features["acceptance"], "open": "./scripts/lab open"}


def watch_options(parser):
    parser.add_argument("--harmony-target", help="one authorized HDC target or @managed for Animation Watch")
    parser.add_argument("--harmony-bundle", help="one foreground HarmonyOS Debug bundle with Animation Watch")


def watch_binding(args):
    from .harmony_device import TARGET
    from .harmony_tools import check_bundle

    target, bundle = getattr(args, "harmony_target", None), getattr(args, "harmony_bundle", None)
    if target is None and bundle is None:
        return None
    require(target and bundle, "--harmony-target and --harmony-bundle together")
    require(target == "@managed" or (TARGET.fullmatch(target) and target.lower() != "any"), "one HDC target")
    check_bundle(bundle)
    return {"target": target, "bundle": bundle}


def launch(args):
    with locked("cutleaf-lab"):
        old = config()
        options = {"port": args.port, "profile": args.profile, "iosOnly": args.ios_only}
        harmony = watch_binding(args)
        if harmony:
            options["harmony"] = harmony
        name, at = getattr(args, "workspace", None), getattr(args, "at", None)
        require(not at or name, "--workspace with --at")
        if name:
            options["workspace"] = lab_snapshot.pin(name, at, args.ios_only)
        if running(old):
            require(
                old.get("workspace") == options.get("workspace")
                and old.get("harmony") == harmony
                and all(old.get(k) == v for k, v in options.items()),
                "stop the running lab before changing options or revision",
            )
            return old
        if old:
            require(not old.get("workspace"), "run ./scripts/lab stop to release the previous snapshot")
            link(old).unlink(missing_ok=True)
        # Fail before provisioning devices. The gateway checks again at publish time.
        check_port(args.port)
        state = {**options, "root": str(ROOT), "run": uuid.uuid4().hex}
        launcher = (
            [ROOT / "scripts/cutleaf", "--docker"]
            if getattr(args, "system_docker", False)
            else [ROOT / "scripts/isolated", "cutleaf"]
        )
        command = [
            *launcher,
            "--touchrig",
            "--port",
            str(args.port),
            "--profile",
            args.profile,
        ]
        if args.ios_only:
            command.append("--ios-only")
        if harmony:
            command.extend(["--harmony-target", harmony["target"], "--harmony-bundle", harmony["bundle"]])
        if name:
            lab_snapshot.prepare(state)
            command.extend(["--snapshot-id", state["run"]])
            # Preserve ownership even if the child fails before writing its link.
            write_json(directory() / "state.json", {**state, "start": None, "pid": None})
        with link(state).open("xb") as private, (directory() / "launcher.log").open("wb") as log:
            proc = subprocess.Popen(
                command,
                cwd=ROOT,
                env={**os.environ, "SIMHARBOR_CUTLEAF_LAB": "1"},
                stdin=subprocess.DEVNULL,
                stdout=private,
                stderr=log,
                start_new_session=True,
            )
        stamp = process(proc.pid)
        if not stamp:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=1)
            raise Failure("LAB_START", "Launcher exited. Check the private launcher.log.", 3)
        state.update(pid=proc.pid, start=stamp)
        write_json(directory() / "state.json", state)
        return state


def stop(state, keep_devices):
    if not state:
        return {"phase": "stopped"}
    require(not (keep_devices and state.get("workspace")), "workspace lab devices are disposable")
    with locked("cutleaf-verification", timeout=0), locked("cutleaf-lab"):
        require(config() == state, "same lab launch")
        if running(state):
            os.kill(state["pid"], signal.SIGINT)
            deadline = time.monotonic() + 120
            while running(state):
                if time.monotonic() > deadline:
                    raise Failure("LAB_BUSY", "Still finishing a request. Retry stop after it completes.", 3)
                time.sleep(0.4)
        link(state).unlink(missing_ok=True)
        if not keep_devices:
            command = [ROOT / "scripts/cutleaf", "--stop", "--profile", state["profile"]]
            if state["iosOnly"]:
                command.append("--ios-only")
            if state.get("workspace"):
                command.extend(["--snapshot-id", state["run"]])
            subprocess.run(command, check=True, cwd=ROOT)
            if state.get("workspace"):
                lab_snapshot.release(state)
        (directory() / "state.json").unlink(missing_ok=True)
    return {"phase": "stopped", "devicesRunning": keep_devices}


def run(args):
    action = args.action
    if action == "workspace":
        tool = ROOT / ("scripts/isolated" if args.args[:1] == ["exec"] else "harbor")
        os.execv(tool, [str(tool), "workspace", *args.args])
    if action == "up":
        require(1024 <= args.port <= 65535, "port")
        require(args.wait >= 0, "non-negative wait")
        state = launch(args)
        print(
            f"Checking the local Docker gateway. Private log at {directory() / 'launcher.log'}", file=sys.stderr
        )
        deadline = time.monotonic() + args.wait
        while True:
            info = probe(state)
            if info["phase"] == "stopped":
                raise Failure("LAB_START", "Startup failed. Check launcher.log and retry up.", 3)
            if info["phase"] == "ready" or not args.wait:
                return info
            if time.monotonic() >= deadline:
                raise Failure(
                    "LAB_TIMEOUT", "Startup is still pending. Check ./scripts/lab status or launcher.log.", 3
                )
            time.sleep(1)
    state = config()
    if action == "stop":
        return stop(state, args.keep_devices)
    info = probe(state)
    if action == "status":
        return info
    if info["phase"] != "ready":
        raise Failure("LAB_OFFLINE", "Check ./scripts/lab status or run ./scripts/lab up.", 3)
    if action == "open":
        # Pass the private link on stdin. Do not put it in argv, stdout or a shell command.
        url = private_url(link(state))
        require(Client(url).port == state["port"], "lab port")
        subprocess.run(
            ["/usr/bin/osascript", "-"],
            input=f"open location {encode(url)}\n".encode(),
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {"phase": "opened"}
    if action == "verify":
        from .lab_verify import verify

        client = Client(private_url(link(state)))
        options = {"android": info["android"], "transfer": args.transfer, "inspect": args.inspect}
        require(info["android"] or not args.transfer, "both platforms for --transfer")
        with locked("cutleaf-verification", timeout=0):
            require(config() == state, "same lab launch")
            if state.get("workspace"):
                if getattr(args, "before_ios_import", None):
                    options["before_ios_import"] = args.before_ios_import
                return lab_snapshot.verify(state, client, **options)
            return verify(client, **options)
    if action == "connect":
        return {
            "mcpServers": {
                "simharbor": {
                    "command": str(ROOT / "harbor"),
                    "args": ["client-mcp", "--url-file", str(link(state))],
                }
            }
        }
    command = "client" if action == "call" else "client-mcp"
    os.execv(ROOT / "harbor", ["harbor", command, "--url-file", str(link(state)), *getattr(args, "args", [])])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    up = actions.add_parser("up", help="start or reuse a local Docker gateway with TouchRig")
    up.add_argument("--port", type=int, default=7418)
    up.add_argument("--profile", choices=("xcode", "bazel"), default="xcode")
    up.add_argument("--ios-only", action="store_true")
    watch_options(up)
    up.add_argument("--workspace", help="attach disposable devices to a trusted Cutleaf workspace")
    up.add_argument("--at", help="pin an ancestor of the selected workspace")
    actions.add_parser("workspace", help="run workspace commands in the lab data directory").add_argument(
        "args", nargs=argparse.REMAINDER
    )
    up.add_argument("--wait", type=int, default=1800, help="seconds to wait for readiness, use 0 for background")
    actions.add_parser("status", help="show authenticated readiness without the private link")
    actions.add_parser("open", help="open the private local page in the default browser")
    actions.add_parser("connect", help="print an MCP configuration pinned to this launch")
    actions.add_parser("mcp", help="connect over stdio to this running lab")
    actions.add_parser("call", help="call a v1 operation").add_argument("args", nargs=argparse.REMAINDER)
    check = actions.add_parser("verify", help="replace the sample edits, verify exports and inspect both streams")
    check.add_argument("--transfer", action="store_true", help="also import each movie on the other device")
    check.add_argument(
        "--inspect", action="store_true", help="verify all six live SDK inspection channels per app"
    )
    actions.add_parser("stop", help="stop this gateway and its sample devices").add_argument(
        "--keep-devices", action="store_true"
    )
    args = parser.parse_args()
    try:
        result = run(args)
        print(encode(result))
        return {"failed": 1, "blocked": 3, "unreachable": 3}.get(result.get("phase"), 0)
    except Failure as exc:
        print(encode({"error": exc.public()}), file=sys.stderr)
        return exc.exit_code
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        print(
            f"Lab operation interrupted ({type(exc).__name__}). Check the private launcher.log.", file=sys.stderr
        )
        return 3
    except KeyboardInterrupt:
        return 130
