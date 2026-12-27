"""Recover an existing native batch without submitting work or invoking a device worker."""

import re
from pathlib import Path

from . import cloud_jobs, sandbox_run
from .cloud_access import revision
from .common import checked_name
from .errors import Failure, require


def _failure(kind, row):
    # Do not forward worker names, compiler locations, logs, or arbitrary error text.
    details = {"phase": row["phase"]}
    code = row.get("error")
    if isinstance(code, str) and re.fullmatch("[A-Z][A-Z0-9_]{0,63}", code):
        details["error"] = code
    stage = row.get("failedStage", row.get("lastStage"))
    if stage in cloud_jobs.STAGES:
        details["stage"] = stage
    if stage == "debug" and row.get("debugAction") in cloud_jobs.DEBUG_ACTIONS.get(kind, ()):
        details["debugAction"] = row["debugAction"]
    step = row.get("failedStep")
    if type(step) is int and 1 <= step <= 96:
        details["failedStep"] = step
    return details


def _batch(client, batch_id):
    response = client.call("job.batchStatus", batchId=revision(batch_id))
    groups = response.get("batches") if isinstance(response, dict) else None
    require(isinstance(groups, list) and len(groups) == 1, "one batch")
    group = groups[0]
    require(isinstance(group, dict) and group.get("batchId") == batch_id, "matching batch ID")
    name, at = checked_name(group.get("workspace")), revision(group.get("revision"))
    jobs = group.get("jobs")
    require(isinstance(jobs, dict) and jobs and set(jobs) <= set(cloud_jobs.MOBILE), "native batch platforms")
    ids, failures = {}, {}
    for kind, row in jobs.items():
        require(
            isinstance(row, dict) and row.get("phase") in ("queued", "running", *cloud_jobs.TERMINAL),
            "native batch job",
        )
        ids[kind] = revision(row.get("jobId"))
        if row["phase"] not in ("completed", "verified"):
            failures[kind] = _failure(kind, row)
    require(len(set(ids.values())) == len(ids), "distinct native jobs")
    if failures:
        raise Failure(
            "RUN_INCOMPLETE",
            "Check batch status and individual job receipts.",
            1,
            batchId=batch_id,
            workspace=name,
            revision=at,
            jobs=ids,
            failures=failures,
        )
    return name, at, jobs


class _ComparisonInputs:
    """Let the viewer reuse exactly the specs and receipts checked against batchStatus."""

    def __init__(self, client, specs, receipts):
        self.client = client
        self.inputs = {r["job"]["jobId"]: {"job.result": r, "job.spec": specs[k]} for k, r in receipts.items()}

    def call(self, op, **scope):
        if op == "workspace.manifest":
            return self.client.call(op, **scope)
        return self.inputs[scope["jobId"]][op]

    def artifact(self, job_id, path):
        return self.client.artifact(job_id, path)


def collect(client, batch_id: str, out: Path) -> dict:
    name, at, jobs = _batch(client, batch_id)
    specs, receipts = {}, {}
    for kind, row in jobs.items():
        key = row["jobId"]
        spec = cloud_jobs.validate(client.call("job.spec", jobId=key))
        require(spec["kind"] == kind, "matching platform spec")
        receipt = client.call("job.result", jobId=key)
        require(isinstance(receipt, dict) and isinstance(receipt.get("artifacts"), dict), "native receipt")
        job, report = receipt.get("job"), receipt.get("report")
        phase = "verified" if spec.get("suite") else "completed"
        require(
            isinstance(job, dict)
            and isinstance(report, dict)
            and job.get("jobId") == job.get("runId", key) == key
            and job.get("name") == name
            and job.get("revision") == at
            and job.get("kind") == kind
            and type(job.get("attempt")) is int
            and type(row.get("attempt")) is int
            and job["attempt"] == row["attempt"] > 0
            and type(job.get("current")) is bool
            and job.get("phase") == report.get("phase") == row["phase"] == phase,
            "matching batch job and verdict",
        )
        # A receipt may be historical. Its identity and completed attempt cannot change
        # even if another revision became current after we read batchStatus.
        require(
            not (report.keys() & {"jobId", "name", "revision", "current", "kind", "attempt"}),
            "worker report without reserved identity fields",
        )
        if spec.get("debug"):
            probe = report.get("debug")
            require(
                isinstance(probe, dict) and probe.get("backend") == cloud_jobs.DEBUGGERS[kind],
                "matching platform debugger",
            )
        specs[kind], receipts[kind] = spec, receipt

    if any("suite" in spec for spec in specs.values()):
        from .cloud_compare import compare

        require(
            set(specs) == set(cloud_jobs.MOBILE)
            and all(s.get("suite") == cloud_jobs.CUTLEAF and s.get("debug") for s in specs.values()),
            "three verified Cutleaf jobs with split debugging",
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        inputs = _ComparisonInputs(client, specs, receipts)
        ids = [jobs[k]["jobId"] for k in cloud_jobs.MOBILE]
        return {"batchId": batch_id, **compare(inputs, ids, out, require_split=True)}

    out.parent.mkdir(parents=True, exist_ok=True)
    results = sandbox_run._collect(client, specs, receipts, out, identity=(name, at, batch_id))
    return {
        "batchId": batch_id,
        "workspace": name,
        "revision": at,
        "directory": str(out),
        "preview": str(out / "index.html"),
        "platforms": results,
    }
