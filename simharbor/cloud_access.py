"""Owner, branch-scoped editor and worker grants. Tokens are returned once and stored as digests."""

import hashlib
import re
import secrets
import time
import uuid

from . import workspace_store as store
from .cloud_jobs import KINDS
from .common import checked_name, encode, parse_json
from .errors import Failure, require

TOKEN = re.compile("[A-Za-z0-9_-]{43}")
REV = re.compile("[0-9a-f]{32}")


def token():
    return secrets.token_urlsafe(32)


def _digest(key):
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def init(owner=None):
    """Only the offline bootstrap process is allowed to establish ownership."""
    with store.connect(write=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS grants (
          id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, policy TEXT NOT NULL,
          expires INTEGER, revoked INTEGER NOT NULL DEFAULT 0)""")
        row = db.execute("SELECT digest FROM grants WHERE id='owner'").fetchone()
        if owner is not None:
            require(isinstance(owner, str) and TOKEN.fullmatch(owner), "owner key")
            value = _digest(owner)
            if row is None:
                db.execute(
                    "INSERT INTO grants VALUES ('owner',?,?,NULL,0)",
                    (value, encode({"grantId": "owner", "role": "owner"})),
                )
                return
            if not secrets.compare_digest(row[0], value):
                raise Failure("WRONG_OWNER", "The existing volume belongs to another installation.", 3)
        if row is None:
            raise Failure("NEEDS_SETUP", "Bootstrap the volume before starting the service.", 3)


def authenticate(key):
    if isinstance(key, str) and TOKEN.fullmatch(key):
        with store.connect() as db:
            row = db.execute(
                "SELECT policy FROM grants WHERE digest=? AND revoked=0 AND (expires IS NULL OR expires>?)",
                (_digest(key), int(time.time())),
            ).fetchone()
            if row:
                return parse_json(row[0])
    raise Failure("AUTH_FAILED", "Credential missing, expired or revoked.", 3)


def allow(ok):
    if not ok:
        raise Failure("ACCESS_DENIED", "Outside the scope of this credential.", 3)


def revision(value):
    require(isinstance(value, str) and REV.fullmatch(value), "revision id")
    return value


def _paths(items):
    require(type(items) is list and len(items) <= 128, "up to 128 authorized paths")
    return {store.relative(path) for path in items}


def _save(policy, ttl):
    require(type(ttl) is int and 1 <= ttl <= 31_536_000, "credential lifetime of 1 second to 1 year")
    value = token()
    public = {"grantId": uuid.uuid4().hex, **policy, "expiresAt": int(time.time()) + ttl}
    with store.connect(write=True) as db:
        db.execute(
            "INSERT INTO grants VALUES(?,?,?,?,0)",
            (public["grantId"], _digest(value), encode(public), public["expiresAt"]),
        )
    return {**public, "token": value}


def agent(name, agent, read, edit, *, check=False, evidence=None, ttl=86400):
    editable = _paths(edit)
    readable = _paths(read) | editable
    require(0 < len(readable) <= 128 and type(check) is bool, "1 to 128 paths and check permission")
    store.Workspace(name).status()
    if evidence is not None:
        from . import cloud_queue

        require(type(evidence) is list and 1 <= len(evidence) <= 16, "1 through 16 evidence job IDs")
        for key in evidence:
            job = cloud_queue.get(revision(key))
            require(
                job["name"] == name
                and job["kind"] in ("ios", "android", "cutleaf")
                and job["phase"] in ("completed", "verified", "failed", "blocked"),
                "finished native task on this branch",
            )
    return _save(
        {
            "role": "agent",
            "agent": checked_name(agent),
            "name": name,
            "read": sorted(readable),
            "edit": sorted(editable),
            "check": check,
            **({"evidence": sorted(set(evidence))} if evidence else {}),
        },
        ttl,
    )


def worker(worker, kinds, *, name=None, at=None, job_id=None, lease_seconds=30, ttl=86400):
    require(
        type(kinds) is list and 1 <= len(kinds) <= len(KINDS) and all(k in KINDS for k in kinds), "worker kinds"
    )
    require(type(lease_seconds) is int and 5 <= lease_seconds <= 300, "lease of 5 to 300 seconds")
    require(name is not None or at is None, "workspace with revision")
    policy = {
        "role": "worker",
        "worker": checked_name(worker),
        "kinds": sorted(set(kinds)),
        "leaseSeconds": lease_seconds,
    }
    if name is not None:
        with store.connect() as db:
            store.Workspace(name).view(db, revision(at) if at is not None else None)
        policy["name"] = name
        if at is not None:
            policy["at"] = at
    require(set(kinds) == {"inspect"} or (name and at), "non-inspection workers must pin a branch and revision")
    if job_id is not None:
        from . import cloud_queue

        job = cloud_queue.get(revision(job_id))
        require(job["name"] == name and job["revision"] == at and job["kind"] in kinds, "matching job")
        policy["jobId"] = job_id
    return _save(policy, ttl)


def revoke(grant_id):
    require(isinstance(grant_id, str) and REV.fullmatch(grant_id), "issued grant id")
    with store.connect(write=True) as db:
        if not db.execute("UPDATE grants SET revoked=1 WHERE id=?", (grant_id,)).rowcount:
            raise Failure("GRANT_MISSING", "Grant not found.", 3)
    return {"grantId": grant_id, "revoked": True}


def listing(before=None, limit=50):
    require(before is None or (type(before) is int and 0 < before < 2**63), "grant cursor")
    require(type(limit) is int and 1 <= limit <= 100, "1 through 100 grants")
    with store.connect() as db:
        rows = db.execute(
            "SELECT rowid,policy,revoked FROM grants WHERE id!='owner' AND (? IS NULL OR rowid < ?) "
            "ORDER BY rowid DESC LIMIT ?",
            (before, before, limit + 1),
        ).fetchall()
        grants = [{**parse_json(r[1]), "revoked": bool(r[2])} for r in rows[:limit]]
    return {"grants": grants, "next": rows[limit - 1][0] if len(rows) > limit else None}
