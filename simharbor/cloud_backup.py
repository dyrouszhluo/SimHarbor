"""Logical backups for moving a trusted installation between independent Docker volumes."""

import base64
import gzip
import hashlib
import sqlite3
import time
import zlib

from . import cloud_access, cloud_jobs, cloud_queue, cloud_store
from . import workspace_store as store
from .common import checked_name, encode, parse_json
from .errors import Failure, require

HEADER = {"format": "simharbor.workspace", "version": 1}
# A fixed column list excludes credentials and lease hashes. Row order preserves
# revision ancestry, job listing order and the event sequence used for FIFO.
TABLES = {
    "objects": "digest,body",
    "revisions": "id,parent,created,note,manifest",
    "merge_parents": "revision,source",
    "branches": "name,head",
    "runs": "id,branch,revision,kind,created,phase,result,artifacts",
    "cloud_workers": "worker,kinds,last_seen",
    "cloud_jobs": "id,actor,request,spec,priority,attempts,attempt,worker,position,expires",
    "cloud_events": "seq,job,event,at,phase,attempt,worker",
}
MAX_LINE = 48 << 20


def _row(value):
    data = (encode(value) + "\n").encode()
    require(len(data) <= MAX_LINE, "bounded backup row")
    return data


def backup(target, owner):
    """Export one read transaction, including committed WAL content, without pausing writes."""
    cloud_access.allow(cloud_access.authenticate(owner)["role"] == "owner")
    with store.connect() as db, gzip.GzipFile(fileobj=target, mode="wb", mtime=0, compresslevel=1) as stream:
        stream.write(_row(HEADER))
        counts = {}
        for table, fields in TABLES.items():
            counts[table] = 0
            for record in db.execute(f"SELECT {fields} FROM {table} ORDER BY rowid"):
                values = list(record)
                if table == "objects":
                    if hashlib.sha256(values[1]).hexdigest() != values[0]:
                        raise Failure("CORRUPT_OBJECT", "Backup stopped on a damaged object.", 4)
                    values[1] = base64.b64encode(values[1]).decode("ascii")
                stream.write(_row([table, *values]))
                counts[table] += 1
        stream.write(_row({"counts": counts}))


def _read(stream):
    data = stream.readline(MAX_LINE + 1)
    require(len(data) <= MAX_LINE and data.endswith(b"\n"), "complete backup record")
    return parse_json(data)


def _validate(db, table, values):
    if table == "objects":
        digest, raw = values
        require(type(raw) is str, "base64 object")
        body = base64.b64decode(raw, validate=True)
        require(len(body) <= store.FILE_LIMIT and hashlib.sha256(body).hexdigest() == digest, "intact object")
        values[1] = body
    elif table == "branches":
        checked_name(values[0])
    elif table in ("revisions", "runs"):
        cloud_access.revision(values[0])
        records = parse_json(values[-1] or "{}")
        objects = cloud_store._records(records)
        if table == "revisions":
            # Preserve pre-portability revisions for history and individual
            # reads. A checkout or a new commit still requires portable names.
            store.check_tree(records, portable=False)
        else:
            # Run outputs are retrieved by exact key, never extracted as a
            # checkout. A Linux job may produce both Report.txt and report.txt.
            for name in records:
                store.relative(name)
            require(len(records) <= 64 and sum(r[1] for r in records.values()) <= store.FILE_LIMIT, "job outputs")
        for key, size in objects.items():
            entry = db.execute("SELECT length(body) FROM objects WHERE digest=?", (key,)).fetchone()
            require(entry and entry[0] == size, "complete object inventory")
    elif table == "cloud_jobs":
        spec = cloud_jobs.validate(parse_json(values[3]))
        entry = db.execute("SELECT kind,phase FROM runs WHERE id=?", (values[0],)).fetchone()
        require(entry and entry["kind"] == spec["kind"], "matching job type")
        require(
            (entry["phase"] == "running") == (values[-1] is not None)
            and (entry["phase"] == "queued") == (values[-2] is not None),
            "consistent scheduler state",
        )
    elif table == "cloud_workers":
        values[2] = 0  # restored workers must check in again


def restore(source):
    """Rebuild an empty database from data only. Never execute SQL from an archive."""
    cloud_store.init()
    cloud_queue.init()
    with store.connect(write=True) as db, gzip.GzipFile(fileobj=source, mode="rb") as stream:
        if any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in TABLES):
            raise Failure("ALREADY_EXISTS", "Restore requires a new, empty installation.", 3)
        try:
            require(_read(stream) == HEADER, "supported backup format")
            counts = dict.fromkeys(TABLES, 0)
            while True:
                row = _read(stream)
                if type(row) is dict:
                    require(row == {"counts": counts} and not stream.read(1), "complete backup")
                    break
                require(type(row) is list and len(row) >= 2 and row[0] in TABLES, "known backup table")
                table, values = row[0], row[1:]
                fields = TABLES[table]
                require(len(values) == fields.count(",") + 1, "matching backup fields")
                _validate(db, table, values)
                placeholders = ",".join("?" for _ in values)
                db.execute(f"INSERT INTO {table} ({fields}) VALUES ({placeholders})", values)
                counts[table] += 1
            require(counts["cloud_jobs"] == counts["runs"], "complete job queue")
            require(not db.execute("PRAGMA foreign_key_check").fetchone(), "valid backup references")
            # Do not continue active leases on another deployment. Respect the
            # attempt limit and append the recovery behind the existing queue.
            db.execute("UPDATE cloud_jobs SET expires=0 WHERE expires IS NOT NULL")
            recovered = cloud_queue._expire(db, time.time(), event="restored")
            return {"counts": counts, **recovered}
        except (
            OSError,
            EOFError,
            ValueError,
            TypeError,
            OverflowError,
            sqlite3.IntegrityError,
            sqlite3.ProgrammingError,
            zlib.error,
            Failure,
        ) as exc:
            raise Failure("INVALID_BACKUP", "Could not verify the Workspace backup.", 3) from exc
