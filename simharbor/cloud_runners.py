"""Run one fresh, authenticated checkout. No host execution in the inspector image."""

import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from .cloud_access import REV
from .cloud_jobs import MOBILE
from .errors import Failure


def authorize(profile, job=None):
    kinds = profile.get("kinds")
    if (
        profile.get("role") != "worker"
        or not profile.get("worker")
        or not isinstance(kinds, list)
        or not kinds
        or not all(isinstance(kind, str) for kind in kinds)
        or type(profile.get("leaseSeconds")) is not int
        or not 5 <= profile["leaseSeconds"] <= 300
    ):
        raise Failure("AUTH_FAILED", "A worker profile is required.", 3)
    privileged = set(kinds) - {"inspect"}
    if privileged and (
        os.getenv("SIMHARBOR_INSPECT_ONLY") == "1"
        or not profile.get("name")
        or not profile.get("at")
        or not privileged <= {"exec", *MOBILE, "cutleaf"}
        or (privileged - {"exec"} and sys.platform != "darwin")
    ):
        raise Failure("AUTH_FAILED", "This worker cannot run the requested capabilities.", 3)
    if job is not None and (
        not isinstance(job.get("jobId"), str)
        or not REV.fullmatch(job["jobId"])
        or (profile.get("jobId") and job["jobId"] != profile["jobId"])
        or job["kind"] not in kinds
        or job["kind"] != job["spec"].get("kind")
        or (profile.get("name") and job["name"] != profile["name"])
        or (profile.get("at") and job["revision"] != profile["at"])
        or job.get("worker", profile["worker"]) != profile["worker"]
    ):
        raise Failure("AUTH_FAILED", "Claim outside this worker's assignment.", 3)


def _docker(root, spec):
    from . import workspace_compute, workspace_store

    # Reuse the local stream protocol and pinned, network-less guest. The private
    # import lives only for this attempt and cannot update the operator's branches.
    revision = workspace_store.initialize("input", root)["revision"]
    args = SimpleNamespace(size=spec["size"], output=spec["outputs"], timeout=spec["timeout"])
    report, outputs, _ = workspace_compute.docker(
        workspace_store.Workspace("input"), revision, args, spec["argv"]
    )
    return report, outputs


def _native(root, spec, job):
    from . import workspace_native

    def materialize(destination, revision):
        # workspace_native gives each device a writable copy with the remote ref.
        shutil.copytree(root, destination, dirs_exist_ok=True)
        return revision

    branch = SimpleNamespace(name=job["name"], materialize=materialize)
    args = SimpleNamespace(platform=spec["kind"], keep=None, **spec)
    workspace_native.validate(args)
    report, outputs, _ = workspace_native.run(branch, job["revision"], args, job["jobId"])
    return report, outputs


def run(root, spec, job):
    kind = spec["kind"]
    if kind == "inspect":
        from .cloud_inspect import inspect

        return inspect(root, spec)
    if os.getenv("SIMHARBOR_INSPECT_ONLY") == "1":
        raise Failure("AUTH_FAILED", "This worker accepts inspection only.", 3)
    if spec.get("suite"):
        from . import cloud_cutleaf

        cloud_cutleaf.preflight(root)
    if kind == "cutleaf":
        from .cloud_mobile import verify

        return verify(root, spec, job)
    from .trio_runner import local_home

    # One job per worker process. Keep the caller's Bazel cache and SDK paths,
    # with a fresh device registry and database outside the source tree.
    if kind == "exec":
        with local_home(root.parent / "home"):
            return _docker(root, spec)
    if kind == "harmony":
        from .cloud_harmony import run_harmony

        return run_harmony(root, spec, job)
    if kind in ("ios", "android"):
        # Device records must survive a failed teardown, independently of the checkout.
        home = Path(tempfile.mkdtemp(prefix=f"sh-native-{job['jobId'][:12]}-", dir="/tmp")).resolve()
        try:
            with local_home(home):
                return _native(root, spec, job)
        finally:
            if list(home.glob("instances/*/state.json")) or list(home.glob("compute/*/android/device.json")):
                raise Failure("STOP_INCOMPLETE", "A local native device requires cleanup.", 3, stage="cleanup")
            shutil.rmtree(home)
    raise Failure("INVALID_ARGUMENT", "Unknown worker operation.")
