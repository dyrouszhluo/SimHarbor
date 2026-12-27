"""Explicit transfers between an owner's local and shared workspaces."""

from pathlib import Path

from . import cloud_jobs
from . import workspace_store as store
from .cloud_client import validate_manifest
from .common import checked_name, new_directory, parse_json
from .errors import require


def push(client, args):
    require(not args.exclude, "--exclude only with project directory uploads")
    with store.connect() as db:
        rev, files = store.Workspace(args.workspace).view(db, args.at)
        entries = [(path, store.get(db, item), item[2]) for path, item in files.items()]
    result = client.publish(args.name, entries, base=args.base, note=args.note)
    return {**result, "localRevision": rev}


def pull(client, args):
    local = checked_name(args.workspace)
    data = client.fetch(args.name, args.at)
    with store.connect(write=True) as db:
        store.unused(db, local)
        for body in data["blobs"].values():
            store.put(db, body)
        note = f"Imported {args.name} at {data['revision']}"
        result = store.save(db, local, data["files"], None, note)
    return {**result, "remoteRevision": data["revision"]}


def review(client, args):
    """Use only pinned remote source and evidence, rendered by the local trusted viewer."""
    from examples.Cutleaf.tools import showcase

    receipt = client.call("job.result", jobId=args.jobId)
    job, report = receipt["job"], receipt["report"]
    require(
        job["kind"] == "cutleaf" and job["phase"] == "verified" and job["jobId"] == args.jobId,
        "a verified Cutleaf job",
    )
    require(
        isinstance(report, dict)
        and report.get("phase") == "verified"
        and set(receipt["artifacts"]) == set(cloud_jobs.PROOFS),
        "complete paired evidence",
    )
    dest = Path(args.out).expanduser().absolute()
    store.check_project_location(dest.resolve())
    scope = {"name": job["name"], "at": job["revision"]}
    files = validate_manifest(client.call("workspace.manifest", **scope), job["name"], job["revision"])["files"]
    outputs = {key: client.artifact(args.jobId, key) for key in cloud_jobs.PROOFS}
    spec = client.call("job.spec", jobId=args.jobId)
    cloud_jobs.validate_result(spec, report, outputs, job=job)
    accepted = parse_json(outputs["acceptance.json"])
    expected = {key: accepted[key] for key in ("workspace", "jobId", "revision", "attempt")}
    with new_directory(dest) as stage:
        for key, body in outputs.items():
            (stage / key).write_bytes(body)
        source = files.get("Media/Coast.mp4")
        if source and source == files.get("ios/Resources/Coast.mp4"):
            (stage / "Coast.mp4").write_bytes(client.get_blob(source[0], **scope))
        showcase.render_workspace(stage, accepted, job["name"])
    return {"preview": str(dest / "index.html"), **expected, "current": job["current"]}
