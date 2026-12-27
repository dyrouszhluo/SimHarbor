"""One pull worker per process. A claim grants access only to its frozen revision."""

import argparse
import os
import re
import signal
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import cloud_runners
from .cloud_jobs import DEBUG_ACTIONS, MOBILE, STAGES
from .common import encode
from .errors import Failure, require

MAX_HEARTBEAT_INTERVAL = 10


class _Lease:
    def __init__(self, client, job):
        self.client = client
        self.job = job
        self.expires = job["expires"]
        self.done = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self.renew, name="worker-heartbeat", daemon=True)

    def __enter__(self):
        self.check()
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.done.set()
        self.thread.join()

    def check(self):
        if self.error:
            raise self.error
        if self.expires <= time.time():
            raise Failure("LEASE_LOST", "The worker lease expired.", 3)

    def renew(self):
        interval = min(MAX_HEARTBEAT_INTERVAL, self.client.profile["leaseSeconds"] / 3)
        delay = interval
        while not self.done.wait(min(delay, max(0.1, (self.expires - time.time()) / 2))):
            try:
                self.check()
                reply = self.client.call("worker.heartbeat", jobId=self.job["jobId"], lease=self.job["lease"])
                self.expires = reply["expires"]
                delay = interval
            except Failure as exc:
                if exc.code == "REMOTE_UNAVAILABLE":
                    delay = min(1, interval / 2)
                    continue
                self.error = exc
                return
            except Exception:
                self.error = Failure("LEASE_LOST", "Could not renew the worker lease.", 3)
                return

    def retry(self, operation):
        # Only replay reads and byte-identical publication. Never rerun a build
        # because its acknowledgement was lost.
        for attempt in range(3):
            self.check()
            try:
                return operation()
            except Failure as exc:
                if exc.code != "REMOTE_UNAVAILABLE" or attempt == 2:
                    raise
                time.sleep(0.25 * 2**attempt)


def _write_diagnostic(folder, filename, data):
    # Keep every lookup relative to a verified directory descriptor. A symlink
    # anywhere in the path or a pre-existing log must not redirect this write.
    path = Path(folder)
    if not path.is_absolute() or ".." in path.parts:
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            return
        create = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(filename, create, 0o600, dir_fd=directory), "wb") as log:
            os.fchmod(log.fileno(), 0o600)
            log.write(data)
    finally:
        os.close(directory)


def _failure_text(failure):
    detail = failure.details.get("detail")
    diagnostics = failure.details.get("diagnostics")
    if not detail and failure.code in ("BUILD_FAILED", "TEST_FAILED") and isinstance(diagnostics, list):
        detail = "\n".join(line[:700] for line in diagnostics[:10] if isinstance(line, str))
    return detail[:7000] if isinstance(detail, str) else ""


def _locations(failure, spec, checkout):
    """Match compiler locations to pinned project paths. Never publish the compiler text."""
    if not isinstance(checkout, dict) or failure.details.get("stage") not in ("build", "test"):
        return []
    prefix = spec.get("subdir", "")
    prefix = prefix + "/" if prefix else ""
    paths = {p.removeprefix(prefix): p for p in checkout.get("paths", ()) if p.startswith(prefix)}
    result = []
    # Match only complete path suffixes. A basename alone does not establish
    # which module a compiler was building. Never open a path from the log.
    for match in re.finditer(
        r"\.(?:java|kt|swift|ets|ts|mm?|cpp|c|h):([1-9][0-9]{0,6})(?=[:\s]|$)", _failure_text(failure)
    ):
        end = match.start(1) - 1
        before = match.string[max(0, end - 513) : end].rsplit("\n", 1)[-1]
        # Prefer the longest match when a root and a module share a filename.
        for index in [0, *(i + 1 for i, ch in enumerate(before) if ch == "/")]:
            key = before[index:]
            if key in paths:
                item = {"path": paths[key], "line": int(match[1])}
                if item not in result:
                    result.append(item)
                break
        if len(result) == 8:
            break
    return result


def _failure_log(client, job, report, failure=None):
    folder = os.getenv("SIMHARBOR_FAILURE_DIR")
    if not folder or job["kind"] not in MOBILE:
        return
    try:
        # Only the opted-in native host needs the bundled redactor.
        from .touchrig.reports import redact

        key, attempt = job["jobId"], job["attempt"]
        if not re.fullmatch("[a-f0-9]{32}", key) or type(attempt) is not int or not 1 <= attempt <= 10:
            return

        def clean(text, limit):
            text = text[: limit + 256]
            for value in (client.profile.get("token"), client.profile.get("url"), job.get("lease")):
                if isinstance(value, str) and value:
                    text = text.replace(value, "[REDACTED]")
            text = re.sub(
                r"(?im)^.*(?:SIMHARBOR_(?:TOKEN|URL|CLOUD_PROFILE)|--(?:profile|token)\b|authorization:"
                r"|[\"'](?:token|lease|profile|argv)[\"']\s*:|(?<![\w-])[a-z0-9_-]{43}(?![\w-])).*$",
                "[REDACTED]",
                text,
            )
            return redact(text)[:limit]

        code = report["error"]
        record = {
            "code": code if re.fullmatch("[A-Z][A-Z0-9_]{0,63}", code) else "WORKER_ERROR",
            "message": clean(str(failure), 512) if failure else "Unexpected native worker error.",
            **{k: report[k] for k in ("stage", "failedStep", "debugAction") if k in report},
        }
        if failure:
            detail = _failure_text(failure)
            if detail:
                record["detail"] = clean(detail, 4000)
        _write_diagnostic(folder, f"{key}-{attempt}.json", (encode(record) + "\n").encode())
    except Exception:
        # A local logging problem cannot change the worker's published verdict.
        return


def _runner(client, job, root, spec, ref, *, check_lease=None):
    if job["kind"] not in MOBILE:
        return cloud_runners.run(root, spec, ref)

    from .workspace_native import observe_stages

    live = True
    previous = None
    denied = None
    start = time.monotonic()

    def check():
        # A progress reply can carry a newer fence than the last heartbeat.
        # Check it at admission, never while a device is being released.
        if denied is not None:
            raise denied
        if check_lease is not None:
            check_lease()

    def notify(stage):
        nonlocal live, previous, denied
        if stage == previous or stage not in STAGES:
            return
        previous = stage
        if os.environ.get("SIMHARBOR_SHOW_STAGES") == "1":
            try:
                print(f"{job['kind']}  {stage}  +{time.monotonic() - start:.1f}s", file=sys.stderr, flush=True)
            except OSError:
                pass
        # Progress is advisory. An older coordinator or a network failure
        # must not interrupt teardown or cause a click to be repeated.
        if live:
            try:
                client.call("worker.progress", jobId=job["jobId"], lease=job["lease"], stage=stage)
            except (OSError, Failure) as exc:
                if isinstance(exc, Failure) and exc.code in ("LEASE_LOST", "AUTH_FAILED", "ACCESS_DENIED"):
                    denied = exc
                live = False

    with observe_stages(notify, check_lease=check):
        return cloud_runners.run(root, spec, ref)


def _execute(client, job, lease):
    from .cloud_jobs import validate, validate_result

    started = time.monotonic()
    checkout = None
    try:
        spec = validate(job["spec"])
        with tempfile.TemporaryDirectory(prefix="simharbor-job-") as directory:
            root = Path(directory).resolve() / "input"
            checkout = lease.retry(lambda: client.checkout_job(job, root))
            lease.check()
            # Runners never need the worker profile, claim token or service URL.
            ref = {key: job[key] for key in ("jobId", "name", "revision", "attempt")}
            report, artifacts = _runner(client, job, root, spec, ref, check_lease=lease.check)
        report["elapsedMs"] = round((time.monotonic() - started) * 1000)
        validate_result(spec, report, artifacts)
    except Failure as exc:
        if exc.code in ("REMOTE_UNAVAILABLE", "LEASE_LOST", "AUTH_FAILED", "ACCESS_DENIED"):
            raise
        phase = "failed" if exc.exit_code == 1 and job["kind"] in MOBILE else "blocked"
        report, artifacts = {"phase": phase, "error": exc.code}, {}
        if exc.details.get("stage") in STAGES:
            report["stage"] = exc.details["stage"]
        action = exc.details.get("debugAction")
        if report.get("stage") == "debug" and action in DEBUG_ACTIONS.get(job["kind"], ()):
            report["debugAction"] = action
        if job["kind"] in MOBILE and checkout:
            locations = _locations(exc, spec, checkout)
            if locations:
                report["locations"] = locations
        # Report the failed UI step without exposing host paths, logs or view contents.
        step = exc.details.get("failedStep")
        if job["spec"].get("suite") and type(step) is int and 1 <= step <= 96:
            report["failedStep"] = step
        details = exc.details.get("report")
        if isinstance(details, dict) and isinstance(details.get("steps"), list):
            failed = details.get("failure") or {}
            index = failed.get("index", len(details["steps"]))
            if type(index) is int and 0 <= index < len(job["spec"].get("steps", [])):
                report["failedStep"] = index + 1
        _failure_log(client, job, report, exc)
    except Exception:
        report, artifacts = {"phase": "blocked", "error": "WORKER_ERROR"}, {}
        _failure_log(client, job, report)
    return report, artifacts


def _poll(client):
    job = client.call("worker.claim")["job"]
    if job is None:
        return None
    cloud_runners.authorize(client.profile, job)
    with _Lease(client, job) as lease:
        report, artifacts = _execute(client, job, lease)
        result = lease.retry(lambda: client.finish(job, report, artifacts))
        return {key: value for key, value in result.items() if key not in ("lease", "spec")}


def run(client, *, once=False, interval=1.0, stop=None):
    """Drain an in-flight job before stopping so native teardown can run."""
    cloud_runners.authorize(client.profile)
    require(0 < interval <= 300, "worker poll interval")
    stop = stop or threading.Event()
    delay = interval
    while not stop.is_set():
        try:
            job = _poll(client)
        except Failure as exc:
            if once or exc.code not in ("REMOTE_UNAVAILABLE", "LEASE_LOST"):
                raise
            stop.wait(delay)
            delay = min(30, delay * 2)
            continue
        if once:
            return {"job": job}
        delay = interval
        if job is None:
            stop.wait(interval)
    return {"job": None}


def run_cli(client, *, once=False, interval=1.0):
    stop = threading.Event()
    previous = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        return run(client, once=once, interval=interval, stop=stop)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main():
    from .cloud_client import Client, load_profile

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    try:
        result = run_cli(Client(load_profile(args.profile)), once=args.once)
        if args.once:
            print(encode(result))
    except Failure as exc:
        print(encode({"error": exc.code}), file=sys.stderr)
        return exc.exit_code
    except Exception:
        print(encode({"error": "WORKER_ERROR"}), file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
