"""Small, explicit RPC surface. Authority always comes from the authenticated grant."""

import base64
import binascii
import inspect
import re

from . import cloud_access as access
from . import cloud_jobs
from . import cloud_queue as queue
from . import cloud_store as remote
from . import workspace_store as store
from .cloud_access import allow, revision
from .errors import Failure, require


def _invoke(fn, args):
    try:
        inspect.signature(fn).bind(**args)
    except TypeError:
        raise Failure("INVALID_ARGUMENT", "Missing or unexpected operation arguments.") from None
    return fn(**args)


def _workspace(policy, operation, args):
    owner = policy["role"] == "owner"
    if not owner:
        allow(args.get("name") == policy["name"])
        if operation in ("read", "diff"):
            allow(args.get("path") in policy["read"])
        elif operation == "edit":
            allow(args.get("path") in policy["edit"])
        elif operation == "commit":
            changes = args.get("changes")
            allow(isinstance(changes, dict) and set(changes).issubset(policy["edit"]))
        else:
            allow(operation == "status")
    if operation in ("edit", "commit", "checkpoint"):
        revision(args.get("base"))
    if operation == "diff" and args.get("base") is not None:
        revision(args["base"])
    if operation == "edit":
        require(all(type(args.get(k)) is str for k in ("before", "after")), "literal replacement")
    if "offset" in args:
        require(type(args["offset"]) is int and args["offset"] >= 0, "nonnegative offset")
    if "at" in args and args["at"] is not None:
        revision(args["at"])
    params = dict(args)
    workspace = store.Workspace(params.pop("name", None))
    routes = {
        "status": workspace.status,
        "read": workspace.read,
        "diff": workspace.diff,
        "edit": workspace.edit,
        "commit": workspace.write_many,
        "files": workspace.files,
        "history": workspace.history,
        "checkpoint": lambda base, note: workspace.commit(base, {}, note),
        "fork": lambda destination, at: workspace.fork(destination, revision(at)),
    }
    require(operation in routes, "workspace operation")
    result = _invoke(routes[operation], params)
    if not owner and operation in ("status", "edit", "commit"):
        return {k: v for k, v in result.items() if k in ("name", "revision", "parent")}
    return result


def _evidence(policy, operation, args):
    """Share selected mobile feedback without disclosing build recipes, logs or movies."""
    key = revision(args["jobId"])
    data = queue.outcome(key)
    job = data["job"]
    allow(job["name"] == policy["name"] and job["kind"] in (*cloud_jobs.MOBILE, "cutleaf"))
    images = ("ios.png", "android.png") if job["kind"] == "cutleaf" else ("screen.png",)
    files = {
        k: v for k, v in data["artifacts"].items() if k in (*images, "touchrig.json") and v["bytes"] <= 10 << 20
    }
    if operation == "artifact":
        allow(set(args) == {"jobId", "path"} and args["path"] in files)
        return store.Workspace(job["name"]).evidence(key, args["path"])[1]
    allow(operation == "result" and set(args) == {"jobId"})
    raw = data["report"] or {}
    report = {"phase": job["phase"]}
    if isinstance(raw.get("error"), str) and re.fullmatch("[A-Z][A-Z_0-9]{0,63}", raw["error"]):
        report["error"] = raw["error"]
    if type(raw.get("failedStep")) is int:
        report["failedStep"] = raw["failedStep"]
    if raw.get("stage") in cloud_jobs.STAGES:
        report["stage"] = raw["stage"]
    if type(raw.get("locations")) is list:
        visible = [
            {"path": item["path"], "line": item["line"]}
            for item in raw["locations"][:8]
            if type(item) is dict
            and item.get("path") in policy["read"]
            and type(item.get("line")) is int
            and 1 <= item["line"] <= 9999999
        ]
        if visible:
            report["locations"] = visible
    for field, keys in (
        ("flow", ("steps", "assertions")),
        (
            "tests",
            (
                "tests",
                "skipped",
                "errors",
                "failures",
                "passedTests",
                "failedTests",
                "skippedTests",
                "totalTestCount",
            ),
        ),
    ):
        item = raw.get(field)
        if type(item) is dict:
            report[field] = {k: item[k] for k in keys if type(item.get(k)) is int}
    summary = {k: job[k] for k in ("jobId", "name", "kind", "phase", "revision", "current", "attempt")}
    return {"job": summary, "report": report, "artifacts": files}


def _jobs(policy, operation, args):
    owner = policy["role"] == "owner"
    actor = policy["grantId"]
    if not owner:
        if operation in ("result", "artifact") and args.get("jobId") in policy.get("evidence", []):
            return _evidence(policy, operation, args)
        allow(policy.get("check") is True)
    if operation == "submit":
        if not owner:
            allow(args.get("name") == policy["name"])
            allow(set(args) <= {"name", "at", "spec", "requestId"})
            spec = cloud_jobs.validate(args.get("spec"))
            allow(spec["kind"] == "inspect" and all(c["path"] in policy["read"] for c in spec["checks"]))

        def submit(name, at, spec, requestId, priority=0, attempts=3):
            return queue.submit(name, at, spec, requestId, priority=priority, attempts=attempts, actor=actor)

        return _invoke(submit, args)
    if operation == "list":
        if not owner:
            allow(args.get("name", policy["name"]) == policy["name"])
        return _invoke(
            lambda name=None, limit=50: queue.listing(name, limit, actor=None if owner else actor), args
        )
    job_id = revision(args.get("jobId"))
    if not owner:
        allow(operation in ("get", "events", "cancel", "result", "artifact"))
        allow(queue.actor(job_id) == actor)
        if operation == "artifact":
            allow(args.get("path") == "report.json")
    if operation == "artifact":
        return _invoke(lambda jobId, path: queue.artifact(jobId, path), args)
    actions = {
        "get": queue.get,
        "spec": queue.spec,
        "events": queue.events,
        "cancel": queue.cancel,
        "result": queue.outcome,
    }
    require(operation in actions and set(args) == {"jobId"}, "job operation and jobId")
    return actions[operation](job_id)


def _worker(policy, operation, args):
    name, at, job_id = policy.get("name"), policy.get("at"), policy.get("jobId")
    worker, seconds = policy["worker"], policy["leaseSeconds"]
    if operation == "claim":
        allow(not args)
        return queue.claim(
            worker,
            policy["kinds"],
            name=name,
            at=at,
            job_id=job_id,
            lease_seconds=seconds,
            grant_id=policy["grantId"],
        )
    extra = {
        "manifest": set(),
        "object": {"digest"},
        "heartbeat": set(),
        "progress": {"stage"},
        "finish": {"report", "artifacts"},
    }
    allow(operation in extra and set(args) == {"jobId", "lease"} | extra[operation])
    key, lease = revision(args["jobId"]), args["lease"]
    allow(not job_id or job_id == key)
    # A new credential with the same worker display name cannot widen an assignment.
    job = queue.get(key) if operation == "finish" else queue.bound(worker, key, lease)
    allow(
        job["kind"] in policy["kinds"] and (not name or name == job["name"]) and (not at or at == job["revision"])
    )
    if operation == "heartbeat":
        return queue.heartbeat(worker, key, lease, lease_seconds=seconds)
    if operation == "progress":
        return queue.progress(worker, key, lease, args["stage"])
    if operation == "manifest":
        return remote.manifest(job["name"], job["revision"])
    if operation == "object":
        return remote.read_object(job["name"], job["revision"], args["digest"])
    artifacts = args["artifacts"]
    require(isinstance(artifacts, dict) and len(artifacts) <= 64, "artifact map")
    try:
        outputs = {k: base64.b64decode(value, validate=True) for k, value in artifacts.items()}
    except (ValueError, TypeError, binascii.Error):
        raise Failure("INVALID_ARGUMENT", "Expected base64 job artifacts.") from None
    return queue.finish(worker, key, lease, args["report"], outputs)


def _merge(name, source, base, at, preview=False, note="", require_job=None):
    # Successful receipts are immutable. The merge transaction rechecks both heads.
    if require_job is not None:
        require(type(require_job) is list and 1 <= len(require_job) <= 32, "one through 32 required jobs")
        for job_id in require_job:
            job = queue.get(revision(job_id))
            if job["name"] != source or job["revision"] != at or job["phase"] not in ("completed", "verified"):
                raise Failure(
                    "CHECK_REQUIRED", "A required job has not passed on this source revision.", 3, jobId=job_id
                )
    return remote.merge(name, source, base, at, preview=preview, note=note)


_OWNER = {
    "stats": remote.stats,
    "workers": lambda: queue.workers(presence=True),
    "job.batch": queue.mobile_batch,
    "job.batchStatus": queue.batch_status,
    "workspace.list": remote.list_workspaces,
    "workspace.missing": remote.missing,
    "workspace.create": remote.create,
    "workspace.manifest": remote.manifest,
    "workspace.object": remote.read_object,
    "workspace.merge": _merge,
    "grant.agent": access.agent,
    "grant.worker": access.worker,
    "grant.revoke": lambda grantId: access.revoke(grantId),
    "grant.list": access.listing,
}


def dispatch(policy, body):
    require(isinstance(body, dict) and set(body) == {"op", "args"}, "RPC envelope")
    op, args = body["op"], body["args"]
    require(type(op) is str and isinstance(args, dict), "operation and arguments")
    if op == "auth.me":
        require(not args, "no arguments")
        return policy
    group, _, operation = op.partition(".")
    if policy["role"] == "worker":
        allow(group == "worker")
        return _worker(policy, operation, args)
    if op in _OWNER:
        allow(policy["role"] == "owner")
        return _invoke(_OWNER[op], args)
    if group == "workspace":
        return _workspace(policy, operation, args)
    if group == "job":
        return _jobs(policy, operation, args)
    raise Failure("ACCESS_DENIED", "Operation not available for this credential.", 3)
