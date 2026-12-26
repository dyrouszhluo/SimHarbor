"""One-shot local Java breakpoints restricted to a managed debug app."""

import contextlib
import math
import os
import re
import select
import subprocess
from pathlib import Path

from . import android
from .common import stop_process
from .errors import Failure, require

HELPER = Path(__file__).with_name("AndroidBreakpoint.java")
MESSAGES = {
    "CLASS_NOT_READY": "Expected exactly one loaded class in the bound application.",
    "NO_LINE": "Choose an executable line with debug line information.",
    "NOT_HIT": "The breakpoint was not hit within 12 seconds. Inspect the app before acting again.",
    "JDI_FAILED": "Cannot inspect the debug app. Check that no other debugger is attached and JDK 17 includes JDI.",
}


def identity(device):
    package = device.state["package"]
    if android.foreground(device) != package:
        raise Failure("APP_NOT_FOREGROUND", "Debug requires the bound application in front.", 3)
    pid = device.command("shell", "pidof", "-s", package, check=False)
    uid = device.command("shell", "run-as", package, "id", "-u", check=False)
    if not pid or not uid or not re.fullmatch(r"[1-9][0-9]{0,8}", pid) or not uid.isdecimal() or int(uid) < 10000:
        raise Failure("DEBUG_UNAVAILABLE", "Expected a running, debuggable application.", 3)
    process = device.command("shell", "ps", "-p", pid, "-o", "UID,NAME")
    if not process or process.splitlines()[-1].split() != [uid, package]:
        raise Failure("PROCESS_CHANGED", "App process does not match its package and UID.", 3)
    return pid, uid


@contextlib.contextmanager
def forward(device, pid):
    target = f"jdwp:{pid}"
    port = device.command("forward", "--no-rebind", "tcp:0", target)
    require(re.fullmatch(r"[1-9][0-9]{3,4}", port) and 1024 <= int(port) <= 65535, "assigned loopback port")
    local = "tcp:" + port

    def owned():
        entries = device.command("forward", "--list").splitlines()
        return any(entry.split() == [device.serial, local, target] for entry in entries)

    try:
        if not owned():
            raise Failure("FORWARD_MISMATCH", "Cannot verify the temporary debugger mapping.", 3)
        yield port
    finally:
        if owned():
            device.command("forward", "--remove", local)
            if owned():
                raise Failure("FORWARD_ACTIVE", "Temporary debug mapping still present.", 3)


def result(lines, package, target, line):
    if not lines or lines[-1] != "HIT":
        code = lines[-1] if lines and lines[-1] in MESSAGES else "JDI_FAILED"
        raise Failure(code, MESSAGES[code], 1 if code == "NOT_HIT" else 3)
    frames, values = [], []
    for row in lines[:-1]:
        parts = row.split("\t")
        if parts[0] == "FRAME" and len(parts) == 4 and parts[1].startswith(package + "."):
            frames.append({"class": parts[1], "method": parts[2], "line": int(parts[3])})
        if parts[0] == "NUMBER" and len(parts) == 5:
            _, kind, name, data_type, raw = parts
            if data_type in ("float", "double"):
                value = float(raw)
                if not math.isfinite(value):
                    continue
            else:
                value = int(raw)
            values.append({"kind": kind, "name": name, "type": data_type, "value": value})
    if not frames or frames[0]["class"] != target or frames[0]["line"] != line:
        raise Failure("DEBUG_MISMATCH", "Breakpoint did not match the selected application location.", 3)
    return {"hit": True, "frames": frames, "numbers": values, "resumed": True}


def inspect(jdk, port, package, target, line, trigger):
    command = [
        jdk / "bin/java",
        "-Djava.awt.headless=true",
        "--add-modules",
        "jdk.jdi",
        HELPER,
        port,
        package,
        target,
        str(line),
    ]
    env = {k: os.environ[k] for k in ("HOME", "TMPDIR", "PATH", "LANG") if k in os.environ}
    with subprocess.Popen(
        command,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as proc:
        try:
            if not select.select([proc.stdout], [], [], 15)[0]:
                raise Failure("DEBUG_TIMEOUT", "Timed out attaching to the app.", 3)
            first = proc.stdout.readline().strip()
            if first != b"READY":
                return result([first.decode("ascii", "replace")], package, target, line)
            trigger()
            output, _ = proc.communicate(timeout=17)
            return result(output.decode("ascii", "replace").splitlines(), package, target, line)
        except subprocess.TimeoutExpired:
            raise Failure(
                "DEBUG_TIMEOUT", "The debugger did not finish. Inspect the app before retrying.", 3
            ) from None
        finally:
            stop_process(proc)


def debug(device, at, tap_id):
    package = device.state["package"]
    match = re.fullmatch(r"([A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+):([1-9][0-9]{0,6})", at)
    require(match and match[1].startswith(package + "."), "class in bound package and positive source line")
    require(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", tap_id), "tap ID")
    target, line = match[1], int(match[2])
    binding = identity(device)
    control = android.interact(device, "ui.check", {"target": tap_id})["element"]
    if identity(device) != binding:
        raise Failure("PROCESS_CHANGED", "Application restarted before debugging.", 3)
    sent = False

    def trigger():
        nonlocal sent
        if identity(device) != binding:
            raise Failure("PROCESS_CHANGED", "Application restarted before tapping.", 3)
        left, top, right, bottom = control["bounds"]
        sent = True
        device.command("shell", "input", "tap", (left + right) // 2, (top + bottom) // 2, timeout=5)

    try:
        with forward(device, binding[0]) as port:
            data = inspect(device.paths["jdk"], port, package, target, line, trigger)
    except Failure as exc:
        exc.details["tapAttempted"] = sent
        raise
    return {**data, "package": package, "pid": int(binding[0]), "at": at, "tapId": tap_id, "forwardRemoved": True}
