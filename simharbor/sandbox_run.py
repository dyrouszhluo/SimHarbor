"""Run one trusted source snapshot through one to three named local native workers."""

import hashlib
import os
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import cloud_jobs, cloud_lab, sandbox_project
from .cloud_access import revision
from .cloud_client import Client, load_profile
from .common import checked_name, encode, mkdir, new_directory, parse_json, write_json
from .errors import Failure, require
from .workspace import check_project_location
from .workspace_store import FILE_LIMIT

ROOT = Path(__file__).resolve().parents[1]


def register(actions):
    sandbox_project.register(actions)
    collect = actions.add_parser("collect", help="Recover completed batch evidence without starting workers")
    collect.add_argument("--batch-id", required=True, help="existing local batch ID")
    collect.add_argument("--out", required=True, type=Path, help="fresh result directory")
    run = actions.add_parser("run", help="Build and test a trusted local app or reviewed Workspace snapshot")
    sandbox_project.add_project_arguments(run)
    run.add_argument("--expect", help="require the SHA-256 from sandbox check before uploading a local project")
    case = actions.add_parser("cutleaf", help="Verify Cutleaf on three native devices and compare exports")
    case.add_argument("--profile", choices=("xcode", "bazel"), default="xcode", help="iOS builder")
    case.add_argument("--crop", choices=tuple(cloud_jobs.CROP_SUITES), default="1:1", help="Coast center crop")
    case.add_argument("--look", choices=tuple(cloud_jobs.LOOKS), default="mono", help="Cutleaf grading recipe")
    for parser in (run, case):
        parser.add_argument("--offline", action="store_true", help="require a prepared Android Maven snapshot")
        parser.add_argument("--workspace", help="use an existing Workspace together with --at")
        parser.add_argument("--at", help="approve this exact source revision instead of importing local files")
        parser.add_argument(
            "--batch-id",
            help="replay an exact pinned batch after interruption. Only queued jobs start a worker",
        )
        parser.add_argument("--out", type=Path, required=True, help="fresh local directory for the results")
        parser.add_argument(
            "--keep-failure-log",
            action="store_true",
            help="keep local failure details in the private cloud home under diagnostics/ (may include project data)",
        )
        parser.add_argument("--allow-harmony-window", action="store_true", help="allow a visible DevEco Emulator")
        parser.add_argument(
            "--allow-unsigned-emulator",
            action="store_true",
            help="allow an unsigned debug HAP only on this worker's disposable emulator",
        )
        parser.add_argument(
            "--parallel-boots", action="store_true", help="also overlap memory-intensive cold boots"
        )
        parser.add_argument(
            "--device-limit",
            type=int,
            choices=(1, 2, 3),
            default=3,
            help="limit concurrent device sessions through cleanup (default 3). Builds can still overlap",
        )


def _specs(args):
    if args.action == "cutleaf":
        bundle = "dev.simharbor.cutleaf"
        return {
            k: dict(kind=k, subdir=k, suite=cloud_jobs.LOOKS[args.look][args.crop], debug=True, **fields)
            for k, fields in (
                # Cutleaf declares its XCTest target in the Xcode project only.
                ("ios", {"profile": args.profile, "touchrig": True, "test": args.profile == "xcode"}),
                ("android", {"package": bundle, "touchrig": True, "test": True, "offline": args.offline}),
                ("harmony", {"package": bundle, "installDeps": True}),
            )
        }
    return sandbox_project.specs(args)


def _source(args, specs):
    """Resolve approval before opening a client. Never rescan a reviewed directory."""
    if args.workspace is not None or args.at is not None:
        require(
            args.action == "cutleaf" or (not args.project and not args.exclude and args.expect is None),
            "choose a local project or a pinned Workspace",
        )
        return checked_name(args.workspace), revision(args.at), None, None
    name = "local-" + uuid.uuid4().hex[:16]
    if args.action == "cutleaf":
        return name, None, None, None
    require(args.project, "--project or --workspace with --at")
    if args.expect is not None:
        require(cloud_jobs.DIGEST.fullmatch(args.expect), "lowercase SHA-256 from sandbox check")
    entries, summary = sandbox_project.prepare(args, specs)
    digest = summary["digest"]
    if args.expect is not None and args.expect != digest:
        raise Failure(
            "DIGEST_MISMATCH", "Project files or jobs changed. Review sandbox check before uploading.", 3
        )
    return name, None, entries, digest


def _environment(args):
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["SIMHARBOR_SHOW_STAGES"] = "1"
    for key in (
        "SIMHARBOR_CLOUD_PROFILE",
        "SIMHARBOR_TOKEN",
        "SIMHARBOR_URL",
        "SIMHARBOR_BOOT_ROOT",
        "SIMHARBOR_FAILURE_DIR",
    ):
        env.pop(key, None)
    if args.keep_failure_log:
        folder = mkdir(cloud_lab.directory() / "diagnostics")
        info = folder.stat()
        require(info.st_uid == os.getuid() and info.st_mode & 0o777 == 0o700, "private diagnostics directory")
        env["SIMHARBOR_FAILURE_DIR"] = str(folder)
    if not args.parallel_boots:
        env["SIMHARBOR_BOOT_ROOT"] = str(cloud_lab.directory())
    env["SIMHARBOR_DEVICE_ROOT"] = str(cloud_lab.directory())
    env["SIMHARBOR_DEVICE_LIMIT"] = str(args.device_limit)
    if args.allow_harmony_window:
        env["SIMHARBOR_HARMONY_WINDOW"] = "1"
    if args.allow_unsigned_emulator:
        env["SIMHARBOR_HARMONY_UNSIGNED"] = "1"
    return env


def _work(job, env):
    # Separate processes keep SDK environments, signal handlers, temporary
    # device homes and heartbeat loops independent. No project shell commands here.
    cmd = [
        sys.executable,
        str(ROOT / "scripts/cloud"),
        "work",
        job["jobId"],
        "--at",
        job["revision"],
        "--worker",
        "local-" + job["kind"] + "-" + job["jobId"][:10],
    ]
    child = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, check=False)
    try:
        value = parse_json(child.stdout)
    except Failure:
        raise Failure("WORKER_EXITED", "Check the job and its lease before retrying.", 3) from None
    if not value.get("ok"):
        raise Failure(value["error"]["code"], "Local worker could not claim or publish the job.", 3)
    require(value["data"].get("jobId") == job["jobId"], "matching worker reply")


def _batch(client, name, at, specs, env, batch_id=None):
    run_id = batch_id or uuid.uuid4().hex
    print(f"batch {run_id}  workspace {name}  at {at}", file=sys.stderr, flush=True)
    # The server adds every platform in one transaction. If only the reply
    # was lost, replaying the ID cannot create another job or change inputs.
    for attempt in range(2):
        try:
            jobs = client.call("job.batch", name=name, at=at, specs=specs, requestId=run_id)
            break
        except Failure as exc:
            if not attempt and exc.code == "REMOTE_UNAVAILABLE":
                continue
            exc.details.update(workspace=name, revision=at, batchId=run_id)
            raise
    require(type(jobs) is dict and set(jobs) == set(specs), "one job per platform")
    for kind, job in jobs.items():
        require(
            type(job) is dict
            and job.get("kind") == kind
            and job.get("name") == name
            and job.get("revision") == at
            and revision(job.get("jobId"))
            and "phase" in job,
            "matching assignment",
        )
        print(f"{kind}  {name}  {at}  job {job['jobId']}", file=sys.stderr, flush=True)

    def execute(job):
        problem = None
        if job["phase"] == "queued":
            try:
                _work(job, env)
            except (Failure, OSError) as exc:
                # The service may have committed a receipt before the CLI
                # lost its connection. Verify it normally, never resubmit.
                problem = exc if isinstance(exc, Failure) else Failure("WORKER_EXITED", "Check local tools.", 3)
        data = client.call("job.result", jobId=job["jobId"])
        if problem and data["job"]["phase"] not in cloud_jobs.TERMINAL:
            raise problem
        return data

    receipts, errors = {}, {}
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        active = {pool.submit(execute, job): kind for kind, job in jobs.items()}
        for future in as_completed(active):
            kind = active[future]
            key = jobs[kind]["jobId"]
            try:
                data = future.result()
                job = data["job"]
                require(
                    job["jobId"] == key and job["name"] == name and job["revision"] == at and job["kind"] == kind,
                    "matching result",
                )
                if job["phase"] not in ("completed", "verified"):
                    report = data.get("report") or {}
                    errors[kind] = {
                        k: report[k]
                        for k in ("error", "failedStep", "stage", "locations", "debugAction")
                        if k in report
                    }
                    if not errors[kind]:
                        errors[kind] = {"phase": job["phase"]}
                    if env.get("SIMHARBOR_FAILURE_DIR") and type(job.get("attempt")) is int:
                        path = Path(env["SIMHARBOR_FAILURE_DIR"]) / f"{key}-{job['attempt']}.json"
                        if not path.is_symlink() and path.is_file():
                            errors[kind]["localLog"] = str(path)
                else:
                    receipts[kind] = data
                print(f"{kind}  {job['phase']}", file=sys.stderr, flush=True)
            except Failure as exc:
                errors[kind] = {"error": exc.code}
    if errors:
        raise Failure(
            "RUN_INCOMPLETE",
            "Inspect the individual job receipts.",
            1,
            workspace=name,
            revision=at,
            batchId=run_id,
            jobs={k: j["jobId"] for k, j in jobs.items()},
            failures=errors,
        )
    return receipts


def _collect(client, specs, receipts, out, *, identity=None):
    results = {}
    with new_directory(out) as stage:
        for kind, raw in specs.items():
            receipt = receipts[kind]
            job = receipt["job"]
            paths = receipt.get("artifacts")
            expected = {"screen.png"}
            if raw.get("debug"):
                expected.add("debug.json")
            if raw.get("touchrig"):
                expected.add("touchrig.json")
            require(type(paths) is dict and set(paths) == expected, "native result files")
            remaining = FILE_LIMIT
            data = {}
            for key, ref in paths.items():
                require(
                    type(ref) is dict
                    and type(ref.get("bytes")) is int
                    and 0 < ref["bytes"] <= remaining
                    and type(ref.get("sha256")) is str
                    and cloud_jobs.DIGEST.fullmatch(ref["sha256"]),
                    "bounded native artifact with SHA-256",
                )
                body = client.artifact(job["jobId"], key)
                if (
                    type(body) is not bytes
                    or len(body) != ref["bytes"]
                    or hashlib.sha256(body).hexdigest() != ref["sha256"]
                ):
                    raise Failure("CORRUPT_OBJECT", "Native evidence differs from its original receipt.", 3)
                remaining -= len(body)
                data[key] = body
            cloud_jobs.validate_result(cloud_jobs.validate(raw), receipt["report"], data, job=job)
            target = stage / kind
            target.mkdir()
            for path, body in data.items():
                (target / path).write_bytes(body)
            write_json(target / "receipt.json", receipt)
            results[kind] = {"jobId": job["jobId"], "current": job["current"], **receipt["report"]}
        if identity:
            from .sandbox_review import write_review

            write_review(stage, *identity, specs, receipts)
    return results


def _owner():
    if not cloud_lab.owner_file().is_file():
        raise Failure("NOT_RUNNING", "Start the local coordinator with scripts/sandbox up.", 3)
    client = Client(load_profile(cloud_lab.owner_file()))
    require(
        client.host in ("127.0.0.1", "::1") and client.profile.get("role") == "owner",
        "local owner profile for this installation",
    )
    return client


def run(args):
    if args.action in ("new", "sync", "check"):
        return sandbox_project.handle(args)
    if args.action == "status":
        query = {"batchId": revision(args.batch_id)} if args.batch_id is not None else {"limit": args.recent}
        return _owner().call("job.batchStatus", **query)
    out = args.out.expanduser().absolute()
    check_project_location(out.resolve())
    require(not out.exists() and not out.is_symlink(), "a new output directory")
    if args.action == "collect":
        from .sandbox_collect import collect

        batch_id = revision(args.batch_id)
        return collect(_owner(), batch_id, out)
    require(sys.platform == "darwin", "local native jobs require a trusted Mac")
    specs = _specs(args)
    for value in specs.values():
        cloud_jobs.validate(value)
    if args.batch_id is not None:
        require(args.workspace and args.at and revision(args.batch_id), "--batch-id needs --workspace and --at")
    name, at, entries, digest = _source(args, specs)
    if at is None:
        project = ROOT / "examples/Cutleaf" if args.action == "cutleaf" else args.project.expanduser()
        require(not out.resolve().is_relative_to(project.resolve()), "output outside the project")
    client = _owner()
    out.parent.mkdir(parents=True, exist_ok=True)
    env = _environment(args)
    if at is None:
        uploaded = (
            client.publish(name, entries)
            if entries is not None
            else client.upload(name, ROOT / "examples/Cutleaf")
        )
        at = revision(uploaded["revision"])
        del entries
    batch_id = args.batch_id or uuid.uuid4().hex
    receipts = _batch(client, name, at, specs, env, batch_id)
    ids = {k: receipts[k]["job"]["jobId"] for k in specs}
    try:
        if args.action == "cutleaf":
            from .cloud_compare import compare

            return {"batchId": batch_id, **compare(client, list(ids.values()), out, require_split=True)}
        results = _collect(client, specs, receipts, out, identity=(name, at, batch_id))
        return {
            "batchId": batch_id,
            **({"digest": digest} if digest else {}),
            "workspace": name,
            "revision": at,
            "directory": str(out),
            "preview": str(out / "index.html"),
            "platforms": results,
        }
    except (Failure, OSError) as exc:
        details = {"workspace": name, "revision": at, "batchId": batch_id, "jobs": ids}
        if isinstance(exc, Failure):
            exc.details.update(details)
            raise
        raise Failure(
            "IO_ERROR", "Check the output path. Reuse the batch to collect results.", 4, **details
        ) from None


def main(args):
    previous = os.umask(0o077)
    try:
        data = run(args)
        print(encode({"ok": True, "data": data}))
        return 1 if "agreement" in data and not data["agreement"]["passed"] else 0
    except Failure as exc:
        print(encode({"ok": False, "error": exc.public()}))
        return exc.exit_code
    except (OSError, UnicodeError):
        print(
            encode(
                {
                    "ok": False,
                    "error": {"code": "IO_ERROR", "message": "Check files and run scripts/sandbox status."},
                }
            )
        )
        return 4
    except KeyboardInterrupt:
        return 130
    finally:
        os.umask(previous)
