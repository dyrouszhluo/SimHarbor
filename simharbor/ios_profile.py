"""Local-only diagnostics for one verified Simulator launch. No remote operation."""

import re
import secrets
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import devices, runtime
from .common import atomic, locked, mkdir, new_directory, now, write_json
from .errors import Failure, require
from .session import idle
from .touchrig.reports import redact

TOOLS = {
    "memory": ("/usr/bin/vmmap", "-summary"),
    "heap": ("/usr/bin/heap", "-noContent"),
    "lsof": ("/usr/sbin/lsof", "-nPl", "-p"),
    "leaks": ("/usr/bin/leaks", "-noContent"),
}
SECTIONS = ("perf", "stacks", "logs", *TOOLS)
LIMIT = 8 * 1024 * 1024


def blocked(reason):
    return {"status": "blocked", "reason": reason}


def snapshot(section, pid, seconds, folder):
    # sample otherwise writes to a public temporary location. Never forward stderr or tool output to the CLI.
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        output = Path(scratch) / "output"
        if section == "stacks":
            cmd = ["/usr/bin/sample", str(pid), str(seconds), "5", "-file", str(output)]
        else:
            cmd = [*TOOLS[section], str(pid)]
        with (Path(scratch) / "stderr").open("wb+") as errors, (Path(scratch) / "stdout").open("wb") as stream:
            result = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=errors,
                env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "TMPDIR": scratch},
                cwd=scratch,
                timeout=30 + (seconds if section == "stacks" else 0),
                check=False,
            )
            errors.seek(0)
            if re.search(
                rb"(?i)permission denied|not permitted|not authorized|cannot inspect", errors.read(4096)
            ):
                return blocked("permission_denied")
        if section != "stacks":
            output = Path(scratch) / "stdout"
        elif not output.is_file():
            return blocked("tool_failed")
        with output.open("rb") as stream:
            data = stream.read(LIMIT + 1)
        text = data[:LIMIT].decode("utf-8", "replace")
        info = {}
        if section == "leaks":
            # leaks(1) reserves exit 1 for findings. Require the matching process summary, too.
            match = re.search(rf"(?m)^Process\s+{pid}:\s+([0-9][0-9,]{{0,20}})\s+leaks?\b", text)
            if not match:
                return blocked("missing_leak_summary")
            info["leakCount"] = int(match[1].replace(",", ""))
        if result.returncode != int(info.get("leakCount", 0) > 0) or not text.strip():
            return blocked("tool_failed")
        path = folder / (section + ".txt")
        atomic(path, redact(text).encode())
        return {"status": "captured", "file": path.name, "truncated": len(data) > LIMIT, **info}


def collect(section, state, pid, seconds, folder):
    try:
        if section == "perf":
            data = runtime.metrics(state, samples=seconds + 1, intervalMs=1000)
            info = {"peakRssBytes": data["peakRssBytes"], "samples": len(data["samples"])}
        elif section == "logs":
            data = runtime.logs(state, seconds=seconds, lines=400)
            info = {"lines": len(data["lines"])}
        else:
            return snapshot(section, pid, seconds, folder)
        path = folder / (section + ".json")
        write_json(path, data)
        return {"status": "captured", "file": path.name, **info}
    except FileNotFoundError:
        return blocked("tool_missing")
    except PermissionError:
        return blocked("permission_denied")
    except subprocess.TimeoutExpired:
        return blocked("timeout")
    except Failure as exc:
        if exc.code not in ("METRICS_UNAVAILABLE", "TOOL_MISSING", "COMMAND_FAILED", "TIMEOUT"):
            raise
        return blocked(exc.code)
    except OSError:
        return blocked("io_error")


def capture(session, seconds, include):
    require(type(seconds) is int and 1 <= seconds <= 60, "seconds (1–60)")
    sections = SECTIONS if include == "all" else include.split(",")
    require(len(set(sections)) == len(sections) and set(sections) <= set(SECTIONS), "profile sections")
    with locked(session.name):
        state = session.state()
        if state.get("task"):
            raise Failure("TASK_ACTIVE", "Use a development simulator outside the frozen task.", 3)
        if devices.verify(state) != "Booted":
            raise Failure("NOT_BOOTED", "Boot the simulator first.", 3)
        idle(state)
        app = runtime.installed(state)
        if type(app.get("pid")) is not int or not 1 < app["pid"] < 2**31:
            raise Failure("APP_NOT_RUNNING", "Launch the installed app first.", 3)
        bound = runtime.target(state)
        root = mkdir(devices.path_for(session.name) / "artifacts") / ("profile-" + secrets.token_hex(8))
        results = {}
        report = {"bundleId": app["bundleId"], "started": now(), "seconds": seconds, "sections": results}
        with new_directory(root) as folder:
            start = time.monotonic()

            def checked(section):
                if section == "logs":
                    # Query the tail of this launch without waiting for sample's symbolication pass.
                    time.sleep(max(0, start + seconds - time.monotonic()))
                if runtime.target(state) != bound:
                    raise Failure("TARGET_MISMATCH", "The app changed. Discarded the profile.", 3)
                return collect(section, state, bound[0], seconds, folder)

            with ThreadPoolExecutor(max_workers=2) as pool:
                pending = {key: pool.submit(checked, key) for key in ("perf", "logs") if key in sections}
                if "stacks" in sections:
                    results["stacks"] = checked("stacks")
                for key, future in pending.items():
                    results[key] = future.result()
            for section in TOOLS:
                if section in sections:
                    results[section] = checked(section)
            if runtime.target(state) != bound:
                raise Failure("TARGET_MISMATCH", "The app changed. Discarded the profile.", 3)
            failed = any(item["status"] == "blocked" for item in results.values())
            report.update(phase="blocked" if failed else "captured", finished=now())
            write_json(folder / "report.json", report)
        report["report"] = str(root / "report.json")
        if failed:
            raise Failure(
                "PROFILE_BLOCKED", "Some sections were unavailable. Inspect sections for details.", 3, **report
            )
        return report
