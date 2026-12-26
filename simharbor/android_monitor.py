"""Opt-in local evidence for a bounded Android capture or APK update watch."""

import re
import tempfile
import time
from pathlib import Path

from . import android_actions, android_apk
from .android_device import Device
from .common import encode, locked, mkdir, now, parse_json, write_json
from .errors import Failure, require


def summary(samples):
    cpus = [row["cpuPercent"] for row in samples]
    frames = [row["frames"] for row in samples]
    delta = None
    if len(frames) >= 2 and all(frames):
        keys = ("rendered", "janky")
        if all(a[k] <= b[k] for a, b in zip(frames, frames[1:]) for k in keys):
            delta = {k: frames[-1][k] - frames[0][k] for k in keys}
    return {
        "samples": len(samples),
        "spanMs": samples[-1]["elapsedMs"] - samples[0]["elapsedMs"],
        "meanCpuPercent": round(sum(cpus) / len(cpus), 2),
        "maxCpuPercent": max(cpus),
        "maxPssKiB": max(row["pssKiB"] for row in samples),
        "maxRssKiB": max(row["rssKiB"] for row in samples),
        "frameDelta": delta,
    }


def history(device, seconds):
    require(1 <= seconds <= 600, "history length in seconds (1–600)")
    path = device.base / "perf.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * 1024**2:
        raise Failure("NO_HISTORY", "Run android perf --seconds first.", 3)
    try:
        record = parse_json(path.read_text())
        samples = record["samples"]
        if record["avd"] != device.state["avd"] or record["package"] != device.state["package"]:
            raise Failure("INSTANCE_CHANGED", "History belongs to another device or app.", 3)
        start = samples[-1]["elapsedMs"] - seconds * 1000
        return {"endedAt": samples[-1]["at"], **summary([row for row in samples if row["elapsedMs"] > start])}
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        raise Failure("INVALID_HISTORY", "Cannot read the latest Android performance capture.", 3) from None


def log_rows(device, lines):
    package = device.state["package"]
    pid = device.command("shell", "pidof", "-s", package, check=False)
    if not pid or not re.fullmatch("[1-9][0-9]{0,8}", pid):
        raise Failure("APP_NOT_RUNNING", "Launch the bound app before saving logs.", 3)
    packages = device.command("shell", "pm", "list", "packages", "-U", "--user", "0", package)
    match = re.search(r"^package:" + re.escape(package) + r" uid:(\d+)$", packages, re.M)
    if not match or not 10000 <= int(match[1]) < 100000:
        raise Failure("UID_UNAVAILABLE", "Cannot confirm app UID for the current package.", 3)
    uid = match[1]

    def check():
        ps = device.command("shell", "ps", "-p", pid, "-o", "UID,NAME", check=False)
        if not ps or ps.splitlines()[-1].split() != [uid, package]:
            raise Failure("PROCESS_CHANGED", "App process changed while saving logs.", 3)

    check()
    text = device.command(
        "logcat", "-d", "--pid=" + pid, "--uid=" + uid, "-v", "epoch", "-v", "usec", "-t", lines
    )
    check()
    return {
        "pid": int(pid),
        "uid": int(uid),
        "lines": [line for line in text.splitlines() if not line.startswith("--------- ")][-lines:],
    }


def changes(previous, current):
    # A tail can contain duplicates. Drop only the exact overlap between successive tails.
    for count in range(min(len(previous), len(current)), 0, -1):
        if previous[-count:] == current[:count]:
            return current[count:]
    return current


def identity(device):
    if not device.state:
        raise Failure("NOT_FOUND", "Run android up first.", 3)
    return tuple(
        device.state.get(key)
        for key in (
            "avd",
            "package",
            "project",
            "module",
            "apkDigest",
            "port",
            "serverPort",
            "server",
            "emulator",
        )
    )


def capture(args):
    mode = args.android_action
    source = None
    if mode == "sync":
        duration = args.watch
        source = Path(args.apk).expanduser()
        source = source.parent.resolve() / source.name
        require(source.suffix.lower() == ".apk", "single local APK")
    else:
        duration = args.seconds
        if mode != "perf":
            require(args.save and 1 <= args.lines <= 1000, "--save and a line limit in 1–1000")
    if duration is None:
        duration = 1
    require(1 <= duration <= 600, "duration in seconds (1–600)")
    with locked("android"):
        device = Device()
        binding = identity(device)
        device.check()
        folder = Path(tempfile.mkdtemp(dir=mkdir(device.root / "artifacts"), prefix=mode + "-"))
    data = folder / "samples.jsonl"
    report = {
        "avd": device.state["avd"],
        "package": device.state["package"],
        "mode": mode,
        "startedAt": now(),
        "path": str(data),
        "report": str(folder / "report.json"),
        "state": "capturing",
        "samples": 0,
    }
    write_json(folder / "report.json", report)
    try:
        with data.open("xb") as stream:
            collect(args, binding, duration, report, stream, source)
        report["state"] = "complete"
    except Failure as exc:
        report.update(state="failed", code=exc.code)
        exc.details["report"] = report["report"]
        if exc.details.get("installed"):
            report.update(installed=True, sha256=exc.details["sha256"])
        raise
    finally:
        if report["state"] == "capturing":
            report["state"] = "interrupted"
        report["endedAt"] = now()
        write_json(folder / "report.json", report)
    return report


def collect(args, binding, duration, report, stream, source):
    previous = []
    samples = []
    last_source = None
    start = time.monotonic()
    next_sample = start
    deadline = start + duration
    for tick in range(duration):
        if next_sample >= deadline:
            break
        time.sleep(max(0, next_sample - time.monotonic()))
        with locked("android"):
            if tick and time.monotonic() >= deadline:
                break
            next_sample = time.monotonic() + 1
            device = Device()
            if identity(device) != binding:
                raise Failure(
                    "INSTANCE_CHANGED", "Android device or application was replaced. Capture stopped.", 3
                )
            stamp = {"at": now(), "elapsedMs": round((time.monotonic() - start) * 1000)}
            if source is not None:
                device.check()
                try:
                    current = android_apk.fingerprint(source)
                    if current == last_source:
                        continue
                    if args.watch:
                        time.sleep(0.2)
                        if current != android_apk.fingerprint(source):
                            last_source = None
                            continue
                except FileNotFoundError:
                    if tick + 1 < duration:
                        last_source = None
                        continue
                    raise Failure("APK_MISSING", "Expected a completed APK at the watched path.", 3) from None
                row = android_apk.sync(device, source, args.launch)
                binding = identity(device)
                last_source = current
                report.update(sha256=row["sha256"], updates=report.get("updates", 0) + int(row["installed"]))
            else:
                if report["mode"] == "perf":
                    row = android_actions.perf(device, history=True)
                    samples.append({**stamp, **row})
                else:
                    row = log_rows(device, args.lines)
                    current = row["lines"]
                    row["lines"] = changes(previous, current)
                    previous = current
                    report["lines"] = report.get("lines", 0) + len(row["lines"])
                if report.setdefault("pid", row["pid"]) != row["pid"]:
                    raise Failure("PROCESS_CHANGED", "The bound app restarted. Start a new capture.", 3)
            entry = (encode({**stamp, **row}) + "\n").encode()
            if stream.tell() + len(entry) > 8 * 1024**2:
                raise Failure("CAPTURE_LIMIT", "Capture reached the 8 MiB limit. Shorten the duration.", 3)
            stream.write(entry)
            stream.flush()
            report["samples"] += 1
    if source is not None and last_source is None:
        raise Failure("APK_MISSING", "Expected a completed APK at the watched path.", 3)
    if samples:
        report.update(summary(samples))
        with locked("android"):
            device = Device()
            if identity(device) != binding:
                raise Failure("INSTANCE_CHANGED", "Binding changed before saving performance history.", 3)
            write_json(
                device.base / "perf.json",
                {"avd": report["avd"], "package": report["package"], "samples": samples},
            )
