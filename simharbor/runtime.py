"""App ownership, Simulator lifecycle and TouchRig's opt-in Debug transports."""

import contextlib
import hashlib
import math
import os
import re
import stat
import subprocess
import time
import uuid
from pathlib import Path

from .build import product_info
from .common import encode, parse_json, run, sim
from .devices import save
from .errors import Failure, require
from .touchrig.app_exit import Launch, alive
from .touchrig.debugger import _identity
from .touchrig.reports import redact
from .touchrig.runtime_contract import public_snapshot, validate_params

_CHANNELS = {"runtime": "AppLoopRuntime", "gatt": "AppLoopGATT"}


def installed(state):
    if not state.get("installed"):
        raise Failure("NO_APP", "Install a simulator build first.", 3)
    return state["installed"]


def container(state, kind="app"):
    path = Path(sim("get_app_container", state["udid"], installed(state)["bundleId"], kind)).resolve()
    # Refuse to address an app outside the managed simulator, even if its PID or name happens to match.
    part = ("Bundle", "Application") if kind == "app" else ("Data", "Application")
    components = (path.parent if kind == "app" else path).parts
    if (
        not path.is_dir()
        or len(components) < 6
        or components[-6].upper() != state["udid"]
        or components[-5:-1] != ("data", "Containers", *part)
    ):
        raise Failure("TARGET_MISMATCH", "The device returned an unexpected app container.", 4)
    return path


def binary_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def exit_diagnosis(state, wait_ms):
    meta = installed(state)
    launch = Launch(Path(meta["app"]), meta["bundleId"], state["udid"], meta["started"], meta["pid"])
    return launch.diagnose(timeout=wait_ms / 1000)


def exited(state, written="none"):
    report = exit_diagnosis(state, 2000)
    raise Failure(
        report["code"],
        report["message"],
        1 if report["code"] == "APP_CRASHED" else 3,
        written=written,
        diagnosis=report,
    )


def require_alive(state):
    meta = installed(state)
    pid = meta.get("pid")
    if not pid:
        raise Failure("APP_NOT_RUNNING", "Launch the installed app first.", 3, written="none")
    if not alive(pid):
        exited(state)
    return pid


def target(state):
    meta = installed(state)
    pid = require_alive(state)
    executable = container(state) / meta["executable"]
    if executable.is_symlink() or binary_digest(executable) != meta.get("binary"):
        raise Failure("TARGET_MISMATCH", "The installed executable changed. Reinstall the build.", 3)
    identity = _identity(pid, executable)
    if list(identity) != meta.get("identity"):
        raise Failure("TARGET_MISMATCH", "The launch identity changed. Relaunch the app.", 3)
    return pid, executable


def process_status(state, waitMs=1000):
    meta = installed(state)
    pid = meta.get("pid")
    if not pid:
        return {"state": "stopped"}
    if alive(pid):
        target(state)
        return {"state": "running", "pid": pid}
    report = exit_diagnosis(state, waitMs)
    return {"state": "exited", "pid": pid, "diagnosis": report}


def metrics(state, samples=1, intervalMs=250):
    """Read only the bound process. Discard a series if the launch identity changed."""
    pid, executable = target(state)
    started = time.monotonic()
    values = []
    for index in range(samples):
        if index:
            time.sleep(intervalMs / 1000)
        text = run(["/bin/ps", "-p", pid, "-o", "%cpu=,rss=,state="], env={"LC_ALL": "C"}, timeout=3, check=False)
        if not text:
            require_alive(state)
            raise Failure("METRICS_UNAVAILABLE", "Could not sample the bound app.", 3)
        try:
            cpu, rss, status = text.split()
            cpu, rss = float(cpu), int(rss)
            if not math.isfinite(cpu) or cpu < 0 or rss < 0:
                raise ValueError
        except ValueError:
            raise Failure("METRICS_UNAVAILABLE", "Unexpected macOS ps output.", 3) from None
        values.append(
            {
                "elapsedMs": round((time.monotonic() - started) * 1000),
                "cpuPercent": cpu,
                "rssBytes": rss * 1024,
                "processState": status,
            }
        )
    if target(state) != (pid, executable):
        raise Failure("TARGET_MISMATCH", "The sampled process changed. Start a new sample.", 3)
    return {"pid": pid, "samples": values, "peakRssBytes": max(item["rssBytes"] for item in values)}


def install(state, product):
    path = Path(product["app"])
    info = product_info(path, product["bundleId"])
    sim("install", state["udid"], path, timeout=180)
    state["installed"] = {
        **info,
        "app": str(path),
        "buildId": product["id"],
        "builder": product.get("kind"),
        "binary": binary_digest(path / info["executable"]),
    }
    if product.get("dsym"):
        state["installed"]["dsym"] = product["dsym"]
    save(state)
    return info


def launch(state, *, arguments=None, env=None, wait=False):
    installed(state)
    options = {"arguments": arguments, "env": env, "wait": wait}
    if "runtime" in state["config"].get("touchrig", []):
        from . import ios_touchrig, worker

        # The worker launches the app itself. No stream credential crosses its RPC boundary.
        data = worker.rpc(state, "touchrig_launch", generation=ios_touchrig.generation(state), options=options)
        state["installed"] = data["installed"]
        return data["result"]
    return _launch(state, **options)


def _launch(state, *, arguments=None, env=None, wait=False, stream=None):
    meta = installed(state)
    options = {"SIMCTL_CHILD_" + k: v for k, v in (env or {}).items()}
    for provider in state["config"].get("touchrig", []):
        options["SIMCTL_CHILD_APPLOOP_" + provider.upper()] = "1"
    if stream:
        options["SIMCTL_CHILD_APPLOOP_STREAM_PORT"] = str(stream.port)
        options["SIMCTL_CHILD_APPLOOP_STREAM_KEY"] = stream.key
    args = ["launch", "--terminate-running-process"]
    if wait:
        args.append("--wait-for-debugger")
    executable = container(state) / meta["executable"]
    start = time.time()
    try:
        text = sim(*args, state["udid"], meta["bundleId"], *(arguments or []), env=options, timeout=90)
    except Failure as exc:
        if stream:
            # simctl diagnostics can echo its launch environment.
            exc.details.pop("detail", None)
        raise
    match = re.search(r":\s*(\d+)\s*$", text)
    if not match:
        raise Failure("LAUNCH_FAILED", "The simulator did not confirm the PID.", 4)
    pid = int(match.group(1))
    meta.update(pid=pid, started=start, identity=None)
    save(state)
    try:
        meta["identity"] = list(_identity(pid, executable))
    except Failure:
        if not alive(pid):
            exited(state, written="unknown")
        raise
    save(state)
    return {"bundleId": meta["bundleId"], "pid": pid, "buildId": meta["buildId"]}


def terminate(state):
    meta = installed(state)
    if meta.get("pid") and alive(meta["pid"]):
        target(state)
        sim("terminate", state["udid"], meta["bundleId"])
    if "runtime" in state["config"].get("touchrig", []):
        from .worker import rpc

        rpc(state, "unbind")
    meta.pop("pid", None)
    save(state)
    return {"state": "stopped"}


def logs(state, seconds=90, lines=80):
    meta = installed(state)
    require(meta.get("pid"), "running app")
    text = sim(
        "spawn",
        state["udid"],
        "log",
        "show",
        "--last",
        f"{seconds}s",
        "--style",
        "compact",
        "--info",
        "--debug",
        "--predicate",
        f"processIdentifier == {int(meta['pid'])}",
        timeout=45,
    )
    # An app that logs its environment must not expose a loopback stream key.
    if "runtime" in state["config"].get("touchrig", []):
        text = re.sub(r"(?i)\b[a-f0-9]{64}\b", "[REDACTED]", text)
    return {"pid": meta["pid"], "lines": redact(text[-32000:].splitlines()[-lines:])}


def lldb_path(path):
    raw = str(path)
    require(raw.isprintable() and chr(96) not in raw, "debugger path")
    return '"' + raw.replace("\\", "\\\\").replace('"', '\\"') + '"'


def symbol_command(dsym):
    path = Path(dsym).expanduser().resolve(strict=True)
    require(path.suffix == ".dSYM" and path.is_dir(), "dSYM")
    return "target symbols add " + lldb_path(path)


def native_lldb(state, flags, dsym=None):
    """Only called by the foreground Mac CLI. LLDB commands can run arbitrary code."""
    pid, _ = target(state)
    args = ["xcrun", "lldb", "-x", "-p", str(pid)]
    dsym = dsym or installed(state).get("dsym")
    if dsym:
        args.extend(["-o", symbol_command(dsym)])
    if installed(state).get("builder") == "bazel":
        from .workspace import workspace

        args.extend(["-o", "settings set target.source-map . " + lldb_path(workspace(state))])
    return subprocess.call([*args, *flags])


@contextlib.contextmanager
def _mailbox(docs, channel):
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    parent = os.open(docs, flags)
    try:
        box = os.open(_CHANNELS[channel], flags, dir_fd=parent)
        try:
            yield box
        finally:
            os.close(box)
    finally:
        os.close(parent)


def _read(box, name):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=box)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if info.st_nlink == 0:
            return None
        require(
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 196608, "Debug SDK response"
        )
        return parse_json(stream.read(196609))


def _exchange(box, payload, channel, deadline, paused):
    request = uuid.uuid4().hex
    body = encode({"id": request, **payload}).encode()
    require(len(body) <= 16384, "Debug SDK request size")
    temp = "." + request
    if _read(box, "request.json") is not None:
        raise Failure("MAILBOX_BUSY", "Another request is present. Inspect this app before trying again.", 3)
    published = False
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=box)
        with os.fdopen(fd, "wb") as file:
            file.write(body)
        os.replace(temp, "request.json", src_dir_fd=box, dst_dir_fd=box)
        published = True
        while time.monotonic() < deadline:
            receipt = _read(box, "response.json")
            if isinstance(receipt, dict) and receipt.get("id") == request:
                if receipt.get("ok") is not True:
                    error = receipt.get("error")
                    code = error.get("code") if isinstance(error, dict) else None
                    code = code if isinstance(code, str) and re.fullmatch("[A-Za-z_]{1,40}", code) else "rejected"
                    raise Failure("SDK_REJECTED", f"{channel} rejected {payload['action']} ({code}).")
                return public_snapshot(channel, receipt.get("snapshot"))
            if paused:
                paused()
            time.sleep(0.045)
        raise Failure(
            "SDK_NO_RECEIPT",
            "Outcome unknown. Read state before considering another mutation.",
            4,
            written="unknown",
        )
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink("request.json" if published else temp, dir_fd=box)


def sdk(state, channel, action="inspect", params=None, *, timeout=5, paused=None):
    validate_params(channel, action, {} if params is None else params)
    if channel not in state["config"].get("touchrig", []):
        raise Failure("SDK_DISABLED", f"Opt in to {channel} in simharbor.json first.", 3)
    target(state)
    if channel == "runtime":
        from . import ios_touchrig, worker

        result = worker.rpc(
            state,
            "touchrig_runtime",
            generation=ios_touchrig.generation(state),
            action=action,
            params=params or {},
            timeout=timeout,
        )
        if result is not None:
            return public_snapshot(channel, result)
    docs = container(state, "data") / "Documents"
    deadline = time.monotonic() + timeout
    while True:
        try:
            with _mailbox(docs, channel) as box:
                if _read(box, "ready.json") == {"version": 1}:
                    return _exchange(box, {"action": action, "params": params or {}}, channel, deadline, paused)
        except FileNotFoundError:
            pass
        except OSError:
            raise Failure("SDK_IO", "The Debug SDK mailbox is unavailable or unsafe.", 4) from None
        if time.monotonic() >= deadline:
            raise Failure(
                "SDK_UNAVAILABLE", f"No {channel} handshake. Connect the TouchRig Debug SDK in this app.", 3
            )
        time.sleep(0.07)
