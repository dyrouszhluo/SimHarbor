"""Local-only scaffold, sync and publication preview for trusted native projects."""

import hashlib
import json
import os
import stat
from pathlib import Path

from . import cloud_jobs, workspace_store
from .cloud_client import publication
from .common import parse_json
from .errors import Failure, require
from .workspace import check_project_location

STARTERS = Path(__file__).resolve().parents[1] / "examples/cloud"
PLAN = "sandbox.json"


def add_project_arguments(parser, *, required=False):
    parser.add_argument("--project", "-p", type=Path, required=required, help="local source directory")
    parser.add_argument("--exclude", action="append", default=[], help="omit a source path glob on import")
    jobs = parser.add_mutually_exclusive_group()
    jobs.add_argument("--spec", action="append", type=Path, help="local job JSON, once per platform")
    jobs.add_argument("--plan", type=Path, help="local job plan (defaults to PROJECT/sandbox.json)")
    parser.add_argument("--platform", action="append", choices=cloud_jobs.MOBILE, help="select a job, repeatable")


def register(actions):
    new = actions.add_parser("new", help="Create a blank three-platform app and local job plan")
    new.add_argument("path", type=Path)
    new.add_argument("--name", help="app name (default: project folder name)")
    new.add_argument("--bundle", help="shared application ID (default: dev.example.<lowercase name>)")
    sync = actions.add_parser("sync", help="Refresh all three generated pages from shared/")
    sync.add_argument("--project", "-p", type=Path, required=True)
    check = actions.add_parser("check", help="Preview local sources and jobs without uploading or building")
    add_project_arguments(check, required=True)
    check.add_argument("--offline", action="store_true", help="request an offline Android build")
    check.add_argument("--files", action="store_true", help="include source paths, digests and executable flags")


def _root(path):
    require(path is not None, "local project directory")
    root = path.expanduser()
    require(not root.is_symlink() and root.is_dir(), "local project directory")
    root = root.resolve()
    check_project_location(root)
    return root


def _read(path, limit):
    try:
        fd = os.open(path.expanduser(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            require(stat.S_ISREG(os.fstat(fd).st_mode), "regular local job or plan")
            body = stream.read(limit + 1)
    except OSError:
        raise Failure("INVALID_ARGUMENT", "Provide a readable local sandbox.json, --plan or --spec.") from None
    require(len(body) <= limit, "bounded local job or plan")
    return parse_json(body)


def _starter(bundle):
    jobs = []
    for kind in cloud_jobs.MOBILE:
        job = _read(STARTERS / f"{kind}-starter.json", 128 << 10)
        require(isinstance(job, dict) and job.get("kind") == kind and "suite" not in job, "starter job")
        if kind != "ios":
            job["package"] = bundle
        cloud_jobs.validate(job)
        jobs.append(job)
    return {"version": 1, "jobs": jobs}


def specs(args):
    if args.spec:
        require(len(args.spec) <= 3, "one through three job files")
        jobs = [_read(path, 128 << 10) for path in args.spec]
    else:
        path = args.plan
        if path is None:
            require(
                args.project and not getattr(args, "workspace", None) and not getattr(args, "at", None),
                "local --spec or --plan for a pinned Workspace",
            )
            path = _root(args.project) / PLAN
        plan = _read(path, 512 << 10)
        require(
            isinstance(plan, dict)
            and set(plan) == {"version", "jobs"}
            and type(plan["version"]) is int
            and plan["version"] == 1,
            "sandbox.json version 1",
        )
        jobs = plan["jobs"]
    require(type(jobs) is list and 1 <= len(jobs) <= 3, "one through three native jobs")
    available = {}
    for job in jobs:
        require(
            isinstance(job, dict) and job.get("kind") in cloud_jobs.MOBILE and "suite" not in job,
            "native job without a suite (use sandbox cutleaf for the stock suite)",
        )
        spec = cloud_jobs.validate(job)
        kind = spec["kind"]
        require(kind not in available, "one job per platform")
        available[kind] = spec
    selected = args.platform or list(available)
    require(
        len(set(selected)) == len(selected) and set(selected) <= available.keys(), "distinct available platforms"
    )
    result = {kind: available[kind] for kind in cloud_jobs.MOBILE if kind in selected}
    if args.offline:
        require("android" in result, "--offline needs an Android job")
        result["android"]["offline"] = True
    return result


def _shared(files, objects):
    from . import trio_project

    # Check the exact publication bytes. Reading that tree again would race local edits.
    def body(key, limit):
        require(key in files and files[key][1] <= limit, "complete trio sources")
        return objects[files[key][0]]

    try:
        meta = parse_json(body("trio.json", 4096))
        require(
            isinstance(meta, dict)
            and set(meta) == {"name", "version", "bundle", "template"}
            and type(meta["version"]) is int
            and meta["version"] == trio_project.VERSION,
            "trio.json",
        )
        trio_project.validate(meta["name"], meta["bundle"], meta["template"])
        packed = trio_project.pack_shared(*(body(path, trio_project.MAX_SIZE) for path in trio_project.SHARED))
        digest = trio_project.digest(packed)
        lock = parse_json(body("trio.lock.json", 4096))
        require(
            isinstance(lock, dict)
            and type(lock.get("version")) is int
            and lock["version"] == trio_project.VERSION
            and lock.get("sha256") == digest,
            "matching asset lock",
        )
        require(
            all(str(path) in files and files[str(path)][0] == digest for path in trio_project.TARGETS.values()),
            "matching generated assets",
        )
        return digest
    except (Failure, UnicodeError):
        raise Failure(
            "ASSETS_STALE", "Restore omitted trio inputs and run scripts/sandbox sync -p PROJECT.", 1
        ) from None


def _summary(spec):
    steps = spec.get("steps", [])
    return {
        **{
            key: spec[key]
            for key in ("profile", "offline", "installDeps", "test", "touchrig")
            if spec.get(key) is not None
        },
        "debug": spec.get("debug", False),
        "steps": len(steps),
        "assertions": sum(item["op"] != "ui.tap" for item in steps),
    }


def prepare(args, specs):
    root = _root(args.project)
    try:
        entries = tuple(workspace_store.scan(root, [*args.exclude, "oh_modules", "*/oh_modules"]))
    except Failure as exc:
        if getattr(args, "files", False):
            raise
        raise Failure(
            exc.code, "Check source sizes and links. Use sandbox check --files for path details.", exc.exit_code
        ) from None
    files, objects = publication(entries)
    summary = {}
    if any(name in files or (root / name).exists() for name in ("trio.json", "trio.lock.json")):
        summary["sharedSha256"] = _shared(files, objects)
    for spec in specs.values():
        prefix = spec["subdir"] + "/" if spec["subdir"] else ""
        require(any(path.startswith(prefix) for path in files), "included files for each selected job directory")
    canonical = json.dumps(
        {"files": files, "jobs": specs}, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    summary.update(
        digest=hashlib.sha256(canonical.encode()).hexdigest(),
        platforms=list(specs),
        jobs={k: _summary(v) for k, v in specs.items()},
        fileCount=len(files),
        bytes=sum(row[1] for row in files.values()),
        objectCount=len(objects),
    )
    if getattr(args, "files", False):
        summary["files"] = [
            {"path": key, "sha256": digest, "bytes": size, "executable": mode}
            for key, (digest, size, mode) in sorted(files.items())
        ]
    return entries, summary


def handle(args):
    from . import trio_project

    if args.action == "new":
        result = trio_project.generate(args.path, args.name, args.bundle, template="blank", plan_factory=_starter)
        return {**result, "plan": str(Path(result["project"]) / PLAN)}
    if args.action == "sync":
        return trio_project.Project.load(_root(args.project)).sync()
    require(args.action == "check", "local project action")
    return prepare(args, specs(args))[1]
