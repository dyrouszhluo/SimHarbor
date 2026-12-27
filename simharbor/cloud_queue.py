"""Durable, revision-pinned jobs. SQLite serializes transitions, never the worker's computation."""

import hashlib
import json
import re
import secrets
import uuid
from time import time

from . import cloud_jobs
from . import workspace_store as store
from .common import checked_name, encode, now, parse_json
from .errors import Failure, require

# runs is authoritative for phase, inputs and results. An event sequence number
# doubles as the FIFO position, so a retry moves behind its waiting peers.
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS cloud_workers(
        worker TEXT PRIMARY KEY, kinds TEXT NOT NULL, last_seen REAL NOT NULL)""",
    # Live contacts are intentionally absent from backups. A replacement
    # grant for the same worker name only becomes live after its first poll.
    """CREATE TABLE IF NOT EXISTS cloud_contacts(
        worker TEXT PRIMARY KEY REFERENCES cloud_workers(worker), grant_id TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS cloud_jobs(
        id TEXT PRIMARY KEY REFERENCES runs(id), actor TEXT NOT NULL, request TEXT NOT NULL,
        spec TEXT NOT NULL, priority INTEGER NOT NULL, attempts INTEGER NOT NULL,
        attempt INTEGER NOT NULL DEFAULT 0, worker TEXT REFERENCES cloud_workers(worker),
        position INTEGER, lease_hash BLOB, expires REAL, UNIQUE(actor,request))""",
    """CREATE TABLE IF NOT EXISTS cloud_events(
        seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES cloud_jobs(id),
        event TEXT NOT NULL, at REAL NOT NULL, phase TEXT NOT NULL,
        attempt INTEGER NOT NULL, worker TEXT)""",
    "CREATE INDEX IF NOT EXISTS cloud_history ON cloud_events(job,seq)",
    "CREATE INDEX IF NOT EXISTS cloud_ready ON cloud_jobs(priority DESC,position) WHERE position IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS cloud_expiry ON cloud_jobs(expires) WHERE expires IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS cloud_busy ON cloud_jobs(worker) WHERE expires IS NOT NULL",
)

_STAGE_LIMIT = 64

_PUBLIC = """
    SELECT r.id AS jobId, r.id AS runId, r.branch AS name, r.revision, r.kind, r.phase,
           r.created, b.head=r.revision AS current, j.worker, j.attempt,
           j.attempts AS maxAttempts, j.priority, j.expires
    FROM cloud_jobs j JOIN runs r ON j.id=r.id JOIN branches b ON r.branch=b.name"""


def init():
    with store.connect(write=True) as db:
        for statement in _SCHEMA:
            db.execute(statement)


def _identity(value):
    require(type(value) is str and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", value), "worker or actor ID")


def _job_id(value):
    require(type(value) is str and re.fullmatch(r"[0-9a-f]{32}", value), "job ID")
    return value


def _revision(value):
    require(type(value) is str and re.fullmatch(r"[0-9a-f]{32}", value), "workspace revision")


def _public(row):
    if row is None:
        raise Failure("JOB_MISSING", "No such job.", 3)
    return {**dict(row), "current": bool(row["current"])}


def _job(db, job_id):
    return _public(db.execute(_PUBLIC + " WHERE j.id=?", (_job_id(job_id),)).fetchone())


def _transition(db, job_id, phase, event, timestamp):
    db.execute("UPDATE runs SET phase=? WHERE id=?", (phase, job_id))
    seq = db.execute(
        """INSERT INTO cloud_events(job,event,at,phase,attempt,worker)
           SELECT id,?,?,?,attempt,worker FROM cloud_jobs WHERE id=?""",
        (event, timestamp, phase, job_id),
    ).lastrowid
    if phase == "queued":
        # Record the worker responsible for expiry before releasing the slot.
        db.execute(
            "UPDATE cloud_jobs SET worker=NULL,lease_hash=NULL,expires=NULL,position=? WHERE id=?",
            (seq, job_id),
        )


def _canonical(value):
    try:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        require(len(text.encode()) <= 256 << 10, "JSON up to 256 KiB")
        return text
    except (TypeError, ValueError, RecursionError):
        raise Failure("INVALID_ARGUMENT", "Expected JSON data.") from None


def submit(name, at, spec, request_id, *, attempts=3, priority=0, actor="owner"):
    workspace = store.Workspace(name)
    _revision(at)
    _identity(actor)
    require(type(request_id) is str and re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", request_id), "requestId")
    require(type(attempts) is int and 1 <= attempts <= 10, "1 to 10 attempts")
    require(type(priority) is int and -100 <= priority <= 100, "priority between -100 and 100")
    spec = cloud_jobs.validate(spec)
    with store.connect(write=True) as db:
        return _insert(db, workspace.name, at, spec, request_id, attempts, priority, actor)


def mobile_batch(name, at, specs, requestId):
    """Submit one pinned app as a group or replay the exact group. Owner RPC only."""
    store.Workspace(name)
    _revision(at)
    _job_id(requestId)
    require(type(specs) is dict and 1 <= len(specs) <= len(cloud_jobs.MOBILE), "one to three platforms")
    validated = {kind: cloud_jobs.validate(spec) for kind, spec in specs.items()}
    require(
        all(kind in cloud_jobs.MOBILE and kind == spec["kind"] for kind, spec in validated.items()),
        "unique named mobile jobs",
    )
    # A colon cannot appear in a public single-job request ID. Keep the whole
    # batch in the existing request ledger without a separate migration.
    prefix = f"mobile:{requestId}:"
    with store.connect(write=True) as db:
        prior = {
            row["request"].removeprefix(prefix)
            for row in db.execute(
                "SELECT request FROM cloud_jobs WHERE actor='owner' AND request GLOB ?", (prefix + "*",)
            )
        }
        if prior and prior != set(validated):
            raise Failure("REQUEST_CONFLICT", "This batch has a different set of platforms.")
        return {
            kind: _insert(db, name, at, spec, prefix + kind, 3, 0, "owner") for kind, spec in validated.items()
        }


def batch_status(batchId=None, limit=10):
    """Return one snapshot of local submissions with no specs, leases or raw output."""
    require(type(limit) is int and 1 <= limit <= 25, "1 to 25 batches")
    match = f"mobile:{_job_id(batchId)}:*" if batchId is not None else "mobile:*"
    with store.connect() as db:
        groups = {}
        rows = db.execute(
            "SELECT id,request FROM cloud_jobs WHERE actor='owner' AND request GLOB ? ORDER BY rowid DESC LIMIT ?",
            (match, limit * len(cloud_jobs.MOBILE)),
        )
        for row in rows:
            _, uid, kind = row["request"].split(":")
            job = _job(db, row["id"])
            if uid not in groups and len(groups) == limit:
                break
            group = groups.setdefault(
                uid,
                {
                    "batchId": uid,
                    "workspace": job["name"],
                    "revision": job["revision"],
                    "current": job["current"],
                    "jobs": {},
                },
            )
            summary = {k: job[k] for k in ("jobId", "phase", "attempt", "worker", "created")}
            if job["phase"] in cloud_jobs.TERMINAL:
                raw = db.execute("SELECT result FROM runs WHERE id=?", (row["id"],)).fetchone()[0]
                report = parse_json(raw) if raw else {}
                error = report.get("error")
                if type(error) is str and re.fullmatch("[A-Z][A-Z0-9_]{0,63}", error):
                    summary["error"] = error
                if report.get("stage") in cloud_jobs.STAGES:
                    summary["failedStage"] = report["stage"]
                if report.get("stage") == "debug" and report.get("debugAction") in cloud_jobs.DEBUG_ACTIONS.get(
                    kind, ()
                ):
                    summary["debugAction"] = report["debugAction"]
                for key in ("failedStep", "elapsedMs"):
                    if type(report.get(key)) is int:
                        summary[key] = report[key]
            last = db.execute(
                """SELECT event,at FROM cloud_events WHERE job=? AND attempt=? AND event GLOB 'stage.*'
                ORDER BY seq DESC LIMIT 1""",
                (row["id"], job["attempt"]),
            ).fetchone()
            if last and job["phase"] != "queued":
                summary.update(lastStage=last["event"].removeprefix("stage."), stageAt=last["at"])
            group["jobs"][kind] = summary
        if batchId is not None and not groups:
            raise Failure("BATCH_MISSING", "No local native batch with this ID.", 3)
        return {"batches": list(groups.values())}


def _insert(db, name, at, spec, request_id, attempts, priority, actor):
    body = _canonical(spec)
    prior = db.execute(
        """SELECT id,spec FROM cloud_jobs WHERE actor=? AND request=?""", (actor, request_id)
    ).fetchone()
    if prior:
        job = _job(db, prior["id"])
        if (job["name"], job["revision"], prior["spec"], job["maxAttempts"], job["priority"]) != (
            name,
            at,
            body,
            attempts,
            priority,
        ):
            raise Failure("REQUEST_CONFLICT", "This requestId belongs to different input.")
        return job
    if store.Workspace(name).head(db) != at:
        raise Failure("STALE_WORKSPACE", "Submit at the current workspace revision.", 3)
    job_id = uuid.uuid4().hex
    db.execute(
        "INSERT INTO runs(id,branch,revision,kind,created,phase) VALUES (?,?,?,?,?,'queued')",
        (job_id, name, at, spec["kind"], now()),
    )
    db.execute(
        "INSERT INTO cloud_jobs(id,actor,request,spec,priority,attempts) VALUES (?,?,?,?,?,?)",
        (job_id, actor, request_id, body, priority, attempts),
    )
    _transition(db, job_id, "queued", "submitted", time())
    return _job(db, job_id)


def _expire(db, timestamp, *, event="expired"):
    rows = db.execute(
        "SELECT id,attempt,attempts FROM cloud_jobs WHERE expires<=? ORDER BY expires,rowid",
        (timestamp,),
    ).fetchall()
    counts = {"requeued": 0, "blocked": 0}
    for row in rows:
        job_id = row["id"]
        if row["attempt"] < row["attempts"]:
            _transition(db, job_id, "queued", event, timestamp)
            counts["requeued"] += 1
        else:
            db.execute("UPDATE cloud_jobs SET lease_hash=NULL,expires=NULL WHERE id=?", (job_id,))
            db.execute(
                "UPDATE runs SET result=?,artifacts='{}' WHERE id=?",
                (encode({"phase": "blocked", "error": "LEASE_EXPIRED"}), job_id),
            )
            _transition(db, job_id, "blocked", event, timestamp)
            counts["blocked"] += 1
    return counts


def sweep():
    with store.connect(write=True) as db:
        return _expire(db, time())


def _duration(seconds):
    require(type(seconds) is int and 1 <= seconds <= 3600, "lease between 1 and 3600 seconds")


def _lease_hash(lease):
    return hashlib.sha256(lease.encode()).digest()


def claim(worker, kinds, *, name=None, at=None, job_id=None, lease_seconds=30, grant_id=None):
    _identity(worker)
    _duration(lease_seconds)
    require(
        type(kinds) in (list, tuple)
        and 1 <= len(kinds) <= len(cloud_jobs.KINDS)
        and all(kind in cloud_jobs.KINDS for kind in kinds)
        and len(set(kinds)) == len(kinds),
        "distinct supported job kinds",
    )
    if name is not None:
        checked_name(name)
    if at is not None:
        _revision(at)
    if job_id is not None:
        _job_id(job_id)
    with store.connect(write=True) as db:
        timestamp = time()
        _expire(db, timestamp)
        db.execute(
            """INSERT INTO cloud_workers(worker,kinds,last_seen) VALUES(?,?,?)
               ON CONFLICT(worker) DO UPDATE SET kinds=excluded.kinds,last_seen=excluded.last_seen
               WHERE last_seen<=excluded.last_seen-5 OR kinds!=excluded.kinds""",
            (worker, encode(sorted(kinds)), timestamp),
        )
        if grant_id is not None:
            changed = db.execute(
                """INSERT INTO cloud_contacts(worker,grant_id) VALUES(?,?)
                   ON CONFLICT(worker) DO UPDATE SET grant_id=excluded.grant_id
                   WHERE grant_id!=excluded.grant_id""",
                (worker, grant_id),
            ).rowcount
            if changed:
                db.execute("UPDATE cloud_workers SET last_seen=? WHERE worker=?", (timestamp, worker))
        if db.execute("SELECT 1 FROM cloud_jobs WHERE worker=? AND expires IS NOT NULL", (worker,)).fetchone():
            return {"job": None}
        placeholders = ",".join("?" for _ in kinds)
        row = db.execute(
            f"""SELECT j.id,j.spec FROM cloud_jobs j JOIN runs r ON j.id=r.id
                WHERE j.position IS NOT NULL AND r.phase='queued' AND r.kind IN ({placeholders})
                  AND (? IS NULL OR r.branch=?) AND (? IS NULL OR r.revision=?) AND (? IS NULL OR j.id=?)
                ORDER BY j.priority DESC,j.position LIMIT 1""",
            (*kinds, name, name, at, at, job_id, job_id),
        ).fetchone()
        if row is None:
            return {"job": None}
        lease = secrets.token_urlsafe(32)
        timestamp = time()
        db.execute(
            """UPDATE cloud_jobs SET position=NULL,worker=?,attempt=attempt+1,lease_hash=?,expires=?
               WHERE id=?""",
            (worker, _lease_hash(lease), timestamp + lease_seconds, row["id"]),
        )
        _transition(db, row["id"], "running", "claimed", timestamp)
        return {"job": {**_job(db, row["id"]), "spec": parse_json(row["spec"]), "lease": lease}}


def _lost():
    return Failure("LEASE_LOST", "Job lease is no longer valid for this worker.", 3)


def _check(db, worker, job_id, lease, timestamp, *, replay=False):
    _identity(worker)
    job = _job(db, job_id)
    digest = db.execute("SELECT lease_hash FROM cloud_jobs WHERE id=?", (job_id,)).fetchone()[0]
    if not (
        job["worker"] == worker
        and digest
        and type(lease) is str
        and len(lease) == 43
        and lease.isascii()
        and secrets.compare_digest(digest, _lease_hash(lease))
    ):
        raise _lost()
    if job["phase"] == "running":
        if timestamp >= job["expires"]:
            raise _lost()
    elif not replay:
        raise _lost()
    return job


def bound(worker, job_id, lease):
    with store.connect() as db:
        return _check(db, worker, job_id, lease, time())


def heartbeat(worker, job_id, lease, *, lease_seconds=30):
    _duration(lease_seconds)
    with store.connect(write=True) as db:
        timestamp = time()
        _check(db, worker, job_id, lease, timestamp)
        expires = timestamp + lease_seconds
        db.execute("UPDATE cloud_jobs SET expires=? WHERE id=?", (expires, job_id))
        db.execute("UPDATE cloud_workers SET last_seen=? WHERE worker=?", (timestamp, worker))
        return {"expires": expires}


def progress(worker, job_id, lease, stage):
    """Record a native worker observation without renewing its lease or transitioning the job."""
    with store.connect(write=True) as db:
        timestamp = time()
        job = _check(db, worker, job_id, lease, timestamp)
        if job["kind"] not in cloud_jobs.MOBILE:
            raise Failure("ACCESS_DENIED", "Only native workers can report job stages.", 3)
        require(type(stage) is str and stage in cloud_jobs.STAGES, "native job stage")
        event = "stage." + stage
        prior = db.execute(
            """SELECT event FROM cloud_events WHERE job=? AND attempt=? AND event GLOB 'stage.*'
               ORDER BY seq DESC LIMIT ?""",
            (job_id, job["attempt"], _STAGE_LIMIT),
        ).fetchall()
        if len(prior) == _STAGE_LIMIT or (prior and prior[0]["event"] == event):
            return {"recorded": False}
        db.execute(
            """INSERT INTO cloud_events(job,event,at,phase,attempt,worker)
               VALUES (?,?,?,'running',?,?)""",
            (job_id, event, timestamp, job["attempt"], worker),
        )
        return {"recorded": True}


def finish(worker, job_id, lease, report, artifacts):
    with store.connect(write=True) as db:
        job = _check(db, worker, job_id, lease, time(), replay=True)
        require(
            type(report) is dict
            and report.get("phase") in ("completed", "verified", "failed", "blocked")
            and not (report.keys() - {"phase"})
            & (job.keys() | {"actor", "requestId", "lease", "spec", "artifacts"}),
            "worker report without reserved fields",
        )
        result = _canonical(report)
        require(
            type(artifacts) is dict
            and all(type(k) is str and type(v) is bytes for k, v in artifacts.items())
            and sum(map(len, artifacts.values())) <= store.FILE_LIMIT,
            "artifact bytes up to 32 MiB total",
        )
        # Only the original worker with the same lease and identical output may
        # recover a lost response. Never replace an already committed receipt.
        if job["phase"] != "running":
            row = db.execute("SELECT result,artifacts FROM runs WHERE id=?", (job_id,)).fetchone()
            records = {k: [hashlib.sha256(v).hexdigest(), len(v), False] for k, v in artifacts.items()}
            if result != row["result"] or records != parse_json(row["artifacts"]):
                raise _lost()
            return job
        spec = db.execute("SELECT spec FROM cloud_jobs WHERE id=?", (job_id,)).fetchone()[0]
        cloud_jobs.validate_result(parse_json(spec), report, artifacts, job=job)
        stored = {k: store.put(db, v) for k, v in artifacts.items()}
        timestamp = time()
        if timestamp >= job["expires"]:
            raise _lost()
        db.execute("UPDATE runs SET result=?,artifacts=? WHERE id=?", (result, encode(stored), job_id))
        db.execute("UPDATE cloud_jobs SET expires=NULL WHERE id=?", (job_id,))
        db.execute("UPDATE cloud_workers SET last_seen=? WHERE worker=?", (timestamp, worker))
        _transition(db, job_id, report["phase"], "finished", timestamp)
        return _job(db, job_id)


def cancel(job_id):
    with store.connect(write=True) as db:
        job = _job(db, job_id)
        if job["phase"] in ("queued", "running"):
            db.execute("UPDATE cloud_jobs SET lease_hash=NULL,expires=NULL,position=NULL WHERE id=?", (job_id,))
            _transition(db, job_id, "cancelled", "cancelled", time())
            return _job(db, job_id)
        return job


def get(job_id):
    with store.connect() as db:
        return _job(db, job_id)


def spec(job_id):
    """Owner-only approval view."""
    with store.connect() as db:
        _job(db, job_id)
        return parse_json(db.execute("SELECT spec FROM cloud_jobs WHERE id=?", (job_id,)).fetchone()[0])


def actor(job_id):
    """Internal grant identity for authorization, never included in the public job."""
    with store.connect() as db:
        _job(db, job_id)
        return db.execute("SELECT actor FROM cloud_jobs WHERE id=?", (job_id,)).fetchone()[0]


def listing(name=None, limit=50, *, actor=None):
    require(type(limit) is int and 1 <= limit <= 200, "1 to 200 jobs")
    if name is not None:
        checked_name(name)
    if actor is not None:
        _identity(actor)
    with store.connect() as db:
        rows = db.execute(
            _PUBLIC
            + """ WHERE (? IS NULL OR r.branch=?) AND (? IS NULL OR j.actor=?)
                          ORDER BY j.rowid DESC LIMIT ?""",
            (name, name, actor, actor, limit),
        )
        return {"jobs": [_public(row) for row in rows]}


def workers(*, presence=False):
    with store.connect() as db:
        now = time()
        rows = db.execute(
            """SELECT w.worker,w.kinds,w.last_seen AS lastSeen,j.id AS jobId,j.expires
               FROM cloud_workers w LEFT JOIN cloud_jobs j ON w.worker=j.worker AND j.expires>?
               ORDER BY w.worker""",
            (now,),
        )
        result = [{**dict(row), "kinds": parse_json(row["kinds"])} for row in rows]
        if presence:
            active = {
                row[0]
                for row in db.execute(
                    """SELECT c.worker FROM cloud_contacts c JOIN grants g ON g.id=c.grant_id
                       WHERE g.revoked=0 AND g.expires>?""",
                    (now,),
                )
            }
            for item in result:
                item["online"] = item["worker"] in active and (
                    item["lastSeen"] >= now - 10 or item["jobId"] is not None
                )
        return {"workers": result}


def events(job_id):
    with store.connect() as db:
        _job(db, job_id)
        rows = db.execute(
            "SELECT seq,event,at,phase,attempt,worker FROM cloud_events WHERE job=? ORDER BY seq", (job_id,)
        )
        return {"events": [dict(row) for row in rows]}


def outcome(job_id):
    with store.connect() as db:
        job = _job(db, job_id)
        row = db.execute("SELECT result,artifacts FROM runs WHERE id=?", (job_id,)).fetchone()
        records = parse_json(row["artifacts"] or "{}")
        return {
            "job": job,
            "report": parse_json(row["result"]) if row["result"] else None,
            "artifacts": {k: {"sha256": v[0], "bytes": v[1]} for k, v in records.items()},
        }


def artifact(job_id, path):
    with store.connect() as db:
        _job(db, job_id)
        row = db.execute("SELECT artifacts FROM runs WHERE id=?", (job_id,)).fetchone()
        records = parse_json(row["artifacts"] or "{}")
        require(type(path) is str and path in records, "saved job artifact")
        return store.get(db, records[path])
