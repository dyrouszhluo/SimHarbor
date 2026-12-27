"""Local receipts. The event feed stores only operation metadata. Private receipts also hold structured results."""

import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import closing

from .common import encode, now
from .devices import path_for
from .errors import Failure, require


def connection(state):
    db = sqlite3.connect(path_for(state["name"]) / "history.sqlite", timeout=8)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS events (
        seq INTEGER PRIMARY KEY, request TEXT UNIQUE, operation TEXT, digest TEXT,
        created TEXT, duration INTEGER, outcome TEXT, result TEXT)""")
    return db


def events(state, after=0, limit=40):
    with closing(connection(state)) as db:
        records = db.execute(
            """SELECT seq, request AS requestId, operation AS op, created,
                             duration AS durationMs, outcome FROM events WHERE seq > ? ORDER BY seq DESC LIMIT ?""",
            (after, limit),
        ).fetchall()
    return {
        "events": [dict(row) for row in reversed(records)],
        "cursor": records[0]["seq"] if records else after,
        "gap": bool(records and records[-1]["seq"] > after + 1),
    }


def execute(state, name, args, request_id, function):
    identity = uuid.uuid4().hex if request_id is None else request_id
    require(type(identity) is str and re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", identity), "requestId")
    context = state.get("task") if name.startswith("agent.") else None
    digest = hashlib.sha256(
        json.dumps([name, args, context], sort_keys=True, allow_nan=False).encode()
    ).hexdigest()
    start = time.monotonic()
    with closing(connection(state)) as db:
        with db:
            # iOS and a paired Android worker can reserve IDs concurrently. Hold the
            # database write lock only for the reservation, never for a device call.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM events WHERE request=?", (identity,)).fetchone()
            if row:
                if row["digest"] != digest:
                    raise Failure(
                        "REQUEST_CONFLICT", "This requestId belongs to a different operation or input.", 2
                    )
                if row["result"] is None:
                    raise Failure(
                        "OUTCOME_UNKNOWN",
                        "An earlier attempt has no receipt. Inspect state before retrying.",
                        4,
                        requestId=identity,
                        written="unknown",
                    )
                prior = json.loads(row["result"])
                if "error" in prior:
                    fields = prior["error"]
                    raise Failure(
                        fields.pop("code"), fields.pop("message"), prior["exitCode"], replayed=True, **fields
                    )
                return {**prior["data"], "replayed": True}
            db.execute(
                "INSERT INTO events(request,operation,digest,created,outcome) VALUES(?,?,?,?,?)",
                (identity, name, digest, now(), "pending"),
            )
        try:
            data = function()
            result = {**data, "requestId": identity, "replayed": False}
        except Failure as exc:
            exc.details["requestId"] = identity
            outcome = exc.code
            payload = {"error": exc.public(), "exitCode": exc.exit_code}
            with db:
                db.execute(
                    "UPDATE events SET outcome=?,duration=?,result=? WHERE request=?",
                    (outcome, int((time.monotonic() - start) * 1000), encode(payload), identity),
                )
            raise
        payload = {"data": result}
        outcome = "ok"
        if name == "agent.verify" and result.get("phase") != "verified":
            outcome = result.get("last", {}).get("failure", {}).get("code", result.get("phase", "unknown"))
        if name == "android.verify" and result.get("phase") != "verified":
            outcome = result.get("phase", "unknown")
        with db:
            db.execute(
                "UPDATE events SET outcome=?,duration=?,result=? WHERE request=?",
                (outcome, int((time.monotonic() - start) * 1000), encode(payload), identity),
            )
        return result
