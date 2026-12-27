"""One pull worker per process. A claim grants access only to its frozen revision."""

import argparse
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import cloud_runners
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


def _execute(client, job, lease):
    from .cloud_jobs import validate, validate_result

    started = time.monotonic()
    try:
        spec = validate(job["spec"])
        with tempfile.TemporaryDirectory(prefix="simharbor-job-") as directory:
            root = Path(directory).resolve() / "input"
            lease.retry(lambda: client.checkout_job(job, root))
            lease.check()
            # Runners never need the worker profile, claim token or service URL.
            ref = {key: job[key] for key in ("jobId", "name", "revision", "attempt")}
            report, artifacts = cloud_runners.run(root, spec, ref)
        report["elapsedMs"] = round((time.monotonic() - started) * 1000)
        validate_result(spec, report, artifacts)
    except Failure as exc:
        if exc.code in ("REMOTE_UNAVAILABLE", "LEASE_LOST", "AUTH_FAILED", "ACCESS_DENIED"):
            raise
        phase = "failed" if exc.exit_code == 1 and job["kind"] in ("ios", "android") else "blocked"
        report, artifacts = {"phase": phase, "error": exc.code}, {}
        # Report the failed UI step without exposing host paths, logs or view contents.
        details = exc.details.get("report")
        if isinstance(details, dict) and isinstance(details.get("steps"), list):
            failed = details.get("failure") or {}
            index = failed.get("index", len(details["steps"]))
            if type(index) is int and 0 <= index < len(job["spec"].get("steps", [])):
                report["failedStep"] = index + 1
    except Exception:
        report, artifacts = {"phase": "blocked", "error": "WORKER_ERROR"}, {}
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
