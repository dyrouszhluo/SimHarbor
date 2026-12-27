"""Operate shared workspaces and a revision-pinned job queue."""

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

from . import cloud_jobs, cloud_lab
from .cloud_client import Client, load_profile, write_profile
from .common import atomic, encode, parse_json
from .errors import Failure, require


def parser():
    root = argparse.ArgumentParser(prog="harbor cloud", description=__doc__, allow_abbrev=False)
    root.add_argument(
        "--profile", default=os.getenv("SIMHARBOR_CLOUD_PROFILE"), help="private connection profile"
    )
    root.add_argument("--pretty", action="store_true")
    commands = root.add_subparsers(dest="command", required=True)

    def cmd(verb, text, *fields, at=False, base=False):
        item = commands.add_parser(verb, help=text, description=text, allow_abbrev=False)
        for name in fields:
            item.add_argument(name)
        if at:
            item.add_argument("--at", required=at == "required", help="pinned revision")
        if base:
            item.add_argument("--base", required=base == "required", help="expected current HEAD")
        return item

    up = cmd("up", "Start or update the local Docker service and its inspection workers")
    up.add_argument("--port", type=int, help="loopback port on first launch (default 7429)")
    up.add_argument("--workers", type=int, default=2)
    cmd("down", "Stop the local deployment and retain all Workspace data")
    cmd("backup", "Write a private snapshot without credentials or lease keys").add_argument(
        "--out", required=True
    )
    restore = cmd("restore", "Restore into a new local Docker installation, then start it with up")
    restore.add_argument("--from", dest="source", required=True)
    restore.add_argument("--port", type=int, help="new loopback port")
    restore.add_argument("--sha256", help="expected backup checksum from the source installation")
    cmd("scale", "Set the number of inspection workers without stopping the service").add_argument(
        "count", type=int
    )
    cmd("whoami", "Show the authenticated role and permissions without credentials")
    cmd("status", "Get deployment health or branch HEAD").add_argument("name", nargs="?")
    cmd("list", "List remote branches")
    push = cmd("push", "Upload missing objects and publish an immutable revision", "name", at=True, base=True)
    inputs = push.add_mutually_exclusive_group(required=True)
    inputs.add_argument("-p", "--project")
    inputs.add_argument("--workspace", help="existing local Workspace")
    push.add_argument("--note", default="Imported project")
    push.add_argument("--exclude", action="append", default=[])
    cmd("checkout", "Download a verified tree to a new folder", "name", "destination", at=True)
    cmd("pull", "Import a verified tree as a new local Workspace", "name", at=True).add_argument(
        "--workspace", required=True
    )
    cmd("history", "Recent checkpoints", "name")
    items = cmd("files", "List project files", "name", at=True)
    items.add_argument("--prefix", default="")
    items.add_argument("--offset", default=0, type=int)
    cmd("read", "Read a UTF-8 file", "name", "path", at=True).add_argument("--offset", default=0, type=int)
    cmd("diff", "Review a file against its parent or --base", "name", "path", at=True, base=True)
    cmd("fork", "Create an independent branch without copying source bytes", "name", "destination", at="required")
    merge = cmd(
        "merge", "Merge --at of source into --base of name", "name", "source", at="required", base="required"
    )
    merge.add_argument("--preview", action="store_true")
    merge.add_argument(
        "--require-job", action="append", help="require a successful job for this source revision (repeatable)"
    )
    merge.add_argument("--note", default="")
    for verb, text in (
        ("commit", "Write a UTF-8 JSON map of paths to file contents from stdin"),
        ("checkpoint", "Name a new revision with unchanged sources"),
        ("write", "Write a single file with --text or - for stdin"),
        ("edit", "Replace one unique literal occurrence"),
    ):
        action = cmd(verb, text, "name", base="required")
        action.add_argument("--note", default="")
        if verb in ("edit", "write"):
            action.add_argument("path")
        if verb == "edit":
            action.add_argument("--before", required=True)
            action.add_argument("--after", required=True)
        elif verb == "write":
            action.add_argument("--text", required=True)
    grant = cmd("grant", "Issue a single-branch agent profile", "name")
    grant.add_argument("--agent", required=True)
    grant.add_argument("--read", action="append", default=[])
    grant.add_argument("--edit", action="append", default=[])
    grant.add_argument("--check", action="store_true", help="allow scoped inspection requests and results")
    grant.add_argument(
        "--evidence",
        action="append",
        metavar="JOB_ID",
        help="share a finished native task's summary, screenshots and TouchRig state (repeatable)",
    )
    worker = cmd("grant-worker", "Authorize one job or a capability pool on a pinned branch revision")
    worker.add_argument("jobId", nargs="?", help="one exact job instead of a pool")
    worker.add_argument("--worker", required=True)
    worker.add_argument("--name", help="workspace of the authorized pool")
    worker.add_argument("--at", help="approved revision of the pool")
    worker.add_argument("--kind", dest="kinds", action="append", choices=cloud_jobs.KINDS)
    worker.add_argument("--lease-seconds", type=int, default=30)
    for action in (grant, worker):
        action.add_argument("--ttl", type=int, default=86400)
        action.add_argument("--out", required=True)
    grants = cmd("grants", "List issued permissions")
    grants.add_argument("--before", type=int, help="cursor from next")
    grants.add_argument("--limit", type=int, default=50)
    cmd("revoke", "Revoke an issued permission immediately", "grantId")
    cmd("mcp", "Serve scoped agent tools over stdio (requires an agent profile)")
    cmd("connect", "Show a stdio MCP configuration for a scoped agent profile")
    submit = cmd("submit", "Enqueue an immutable job, no automatic host execution", "name", at="required")
    submit.formatter_class = argparse.RawDescriptionHelpFormatter
    submit.epilog = (
        'Example --spec \'{"kind":"inspect","checks":[{"path":"App.swift","contains":"Save"},'
        '{"path":"App.swift","excludes":"TODO"}]}\'\n'
        "Each rule has a relative path plus at most one of contains, excludes or sha256. "
        "Path alone checks existence.\n"
        "Agents can only inspect readable files. Native owner examples are in examples/cloud/."
    )
    submit.add_argument("--spec", default='{"kind":"inspect"}', help="JSON job definition or - for stdin")
    submit.add_argument("--request-id", help="repeatable key for identical retries (defaults to a UUID)")
    submit.add_argument("--priority", type=int)
    submit.add_argument("--attempts", type=int)
    items = cmd("jobs", "Recent authorized jobs")
    items.add_argument("name", nargs="?")
    items.add_argument("--limit", type=int, default=50)
    cmd("job", "Read a job and its current/obsolete flag", "jobId").add_argument("--spec", action="store_true")
    cmd("events", "Inspect task transitions and lease recovery", "jobId")
    cmd("result", "Get receipt and artifact digests", "jobId")
    cmd("artifact", "Download one checksum-verified artifact", "jobId", "path").add_argument(
        "--out", required=True
    )
    cmd("review", "Export the verified Cutleaf results and offline viewer", "jobId").add_argument(
        "--out", required=True
    )
    compare = cmd("compare", "Recheck and compare three native Cutleaf results from one revision")
    compare.add_argument("jobIds", nargs=3, metavar="JOB")
    compare.add_argument("--out", required=True)
    cmd("cancel", "Invalidate pending or running work", "jobId")
    cmd("wait", "Wait until terminal and return a verdict exit status", "jobId").add_argument(
        "--timeout", default=300, type=int
    )
    cmd("workers", "Worker capabilities, last contacts and active leases")
    work = cmd("work", "Authorize and run this exact trusted job on this host", "jobId")
    work.add_argument("--worker", help="worker name (default unique per invocation)")
    work.add_argument("--at", help="also require this input revision")
    cmd("worker", "Consume jobs using a worker profile").add_argument("--once", action="store_true")
    return root


def _stdin():
    body = sys.stdin.buffer.read((3 << 20) + 1)
    require(len(body) <= 3 << 20, "up to 3 MiB of stdin")
    return body.decode("utf-8")


def _issue(client, op, args):
    dest = Path(args.pop("out")).expanduser().absolute()
    require(
        dest.parent.is_dir() and not dest.exists() and not dest.is_symlink(),
        "new profile in an existing directory",
    )
    if op == "grant-worker":
        if "jobId" in args:
            require(not {"kinds", "name", "at"}.intersection(args), "one job or one pinned pool")
            job = client.call("job.get", jobId=args.pop("jobId"))
            args.update(kinds=[job["kind"]], name=job["name"], at=job["revision"], job_id=job["jobId"])
        else:
            require({"kinds", "name", "at"}.issubset(args), "--name, --at and --kind for a worker pool")
    grant = client.call("grant.worker" if op == "grant-worker" else "grant.agent", **args)
    try:
        record = write_profile(dest, dict(grant, url=client.profile["url"]))
    except BaseException:
        client.call("grant.revoke", grantId=grant["grantId"])
        raise
    return {**record, "profile": str(dest)}


def _work(client, args):
    from . import cloud_worker

    is_owner = args.command == "work"
    grant = None
    if is_owner:
        job = client.call("job.get", jobId=args.jobId)
        require(job["phase"] == "queued", "queued job")
        require(args.at is None or job["revision"] == args.at, "approved revision")
        grant = client.call(
            "grant.worker",
            worker=args.worker or ("host-" + uuid.uuid4().hex[:12]),
            kinds=[job["kind"]],
            name=job["name"],
            at=job["revision"],
            job_id=job["jobId"],
            ttl=7200,
        )
        worker = Client(dict(grant, url=client.profile["url"]))
    else:
        worker = client
    try:
        policy = worker.call("auth.me")
        require(policy["role"] == "worker", "worker credential")
        for key, value in policy.items():
            require(worker.profile.get(key) == value, "matching worker profile")
        if set(policy["kinds"]) & {"exec", "cutleaf"}:
            cloud_lab.engine()
        result = cloud_worker.run_cli(worker, once=is_owner or args.once)
        if is_owner:
            if result["job"] is None:
                raise Failure("JOB_BUSY", "No longer queued or this worker is busy. Check job status.", 3)
            return result["job"]
        return result
    finally:
        if grant:
            client.call("grant.revoke", grantId=grant["grantId"])


def handle(client, args):
    op = args.command
    if op == "compare":
        from . import cloud_compare

        return cloud_compare.compare(client, args.jobIds, Path(args.out).expanduser().absolute())
    if op == "connect":
        require(args.profile and client.call("auth.me")["role"] == "agent", "a scoped agent profile")
        profile = Path(args.profile).expanduser().absolute()
        return {
            "mcpServers": {
                "simharbor-workspace": {
                    "command": str(cloud_lab.ROOT / "scripts/cloud"),
                    "args": ["--profile", str(profile), "mcp"],
                }
            }
        }
    values = {k: v for k, v in vars(args).items() if k not in {"command", "profile", "pretty"} and v is not None}
    if op == "status" and not args.name:
        policy = client.call("auth.me")
        if policy["role"] == "agent":
            return client.call("workspace.status", name=policy["name"])
        workers = client.call("workers")["workers"]
        return {
            "url": client.profile["url"],
            **client.call("stats"),
            "workers": [
                r["worker"] for r in workers if r.get("online", r["lastSeen"] >= time.time() - 10 or r["jobId"])
            ],
        }
    if op == "push":
        if args.project:
            require(args.at is None, "--at only with a local Workspace")
            return client.upload(args.name, args.project, exclude=args.exclude, base=args.base, note=args.note)
        from .cloud_sync import push

        return push(client, args)
    if op in ("pull", "review"):
        from .cloud_sync import pull, review

        return (pull if op == "pull" else review)(client, args)
    if op == "checkout":
        return client.checkout(args.name, args.destination, args.at)
    if op == "write":
        op = "commit"
        path, text = values.pop("path"), values.pop("text")
        values["changes"] = {path: _stdin() if text == "-" else text}
    elif op == "commit":
        values["changes"] = parse_json(_stdin())
    if op in (
        "status",
        "history",
        "list",
        "files",
        "read",
        "diff",
        "edit",
        "commit",
        "checkpoint",
        "fork",
        "merge",
    ):
        return client.call("workspace." + op, **values)
    if op in ("grant", "grant-worker"):
        return _issue(client, op, values)
    if op in ("work", "worker"):
        return _work(client, args)
    if op == "submit":
        spec = values.pop("spec")
        request_id = values.pop("request_id", uuid.uuid4().hex)
        job = client.call(
            "job.submit", requestId=request_id, spec=parse_json(_stdin() if spec == "-" else spec), **values
        )
        return {**job, "requestId": request_id}
    if op == "job":
        job = client.call("job.get", jobId=args.jobId)
        if args.spec:
            job["spec"] = client.call("job.spec", jobId=args.jobId)
        return job
    if op == "wait":
        require(0 <= args.timeout <= 86400, "wait timeout")
        return client.wait(args.jobId, args.timeout)
    if op == "artifact":
        data = client.artifact(args.jobId, args.path)
        path = Path(args.out).expanduser().absolute()
        atomic(path, data, exclusive=True)
        return {"path": str(path), "bytes": len(data)}
    routes = {
        "revoke": "grant.revoke",
        "whoami": "auth.me",
        "grants": "grant.list",
        "workers": "workers",
        "jobs": "job.list",
        "events": "job.events",
        "cancel": "job.cancel",
        "result": "job.result",
    }
    return client.call(routes[op], **values)


def main(argv=None):
    os.umask(0o077)
    args = parser().parse_args(argv)
    status = 0
    try:
        if args.command in ("backup", "restore"):
            require(not args.profile, "local deployment without a remote profile")
            if args.command == "backup":
                data = cloud_lab.backup(args.out)
            else:
                data = cloud_lab.restore(args.source, args.port, args.sha256)
        elif args.command in ("up", "down", "scale"):
            require(not args.profile, "local deployment without a remote profile")
            data = cloud_lab.manage(
                args.command, getattr(args, "port", None), getattr(args, "workers", getattr(args, "count", 2))
            )
        else:
            client = Client(load_profile(args.profile or cloud_lab.owner_file()))
            if args.command == "mcp":
                from . import cloud_mcp

                return cloud_mcp.serve(client)
            data = handle(client, args)
        if args.command in ("wait", "work", "worker"):
            job = data.get("job", data) or {}
            status = {"blocked": 3, "failed": 1, "cancelled": 1}.get(job.get("phase"), 0)
        if args.command == "compare" and not data["agreement"]["passed"]:
            status = 1
        response = data if args.command == "connect" else {"ok": True, "data": data}
    except Failure as exc:
        response, status = {"ok": False, "error": exc.public()}, exc.exit_code
    except (OSError, UnicodeError) as exc:
        response, status = {"ok": False, "error": {"code": "IO_ERROR", "message": str(exc)}}, 4
    except KeyboardInterrupt:
        return 130
    print(
        json.dumps(response, ensure_ascii=False, indent=2) if args.pretty else encode(response),
        file=sys.stderr if args.command == "mcp" else sys.stdout,
    )
    return status
