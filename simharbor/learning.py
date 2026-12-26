"""Evidence-backed retrieval across fresh workspaces. No model text or untrusted instructions are promoted."""

import json
import sqlite3
from collections import Counter
from contextlib import closing

from .common import encode, home, mkdir


def database():
    db = sqlite3.connect(mkdir(home()) / "evaluations.sqlite", timeout=8)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS attempts (
        project TEXT, spec TEXT, task TEXT, sequence INTEGER, scenario TEXT, experiment TEXT,
        status TEXT, signature TEXT, source TEXT, duration INTEGER, hits INTEGER, edits INTEGER,
        verified INTEGER, regression INTEGER, files TEXT, used_hint INTEGER, started TEXT,
        PRIMARY KEY (task,sequence))""")
    db.execute("""CREATE TABLE IF NOT EXISTS drivers (
        id TEXT PRIMARY KEY, task TEXT, reads INTEGER, bytes INTEGER, steps INTEGER, hint_first INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS environments (
        task TEXT PRIMARY KEY, device TEXT, runtime TEXT, profile TEXT, recall INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS source_reads (
        task TEXT PRIMARY KEY, reads INTEGER, size INTEGER, hint INTEGER)""")
    return db


def record_read(task, result):
    """Count returned source bytes across clients, excluding reads after the task closes."""
    if task["phase"] in ("verifying", "verified", "exhausted"):
        return
    count = len(result["text"].encode())
    hinted = any(item["path"] == result["path"] for item in lessons(task))
    with closing(database()) as db, db:
        db.execute(
            """INSERT INTO source_reads(task,reads,size,hint) VALUES(?,1,?,?)
               ON CONFLICT(task) DO UPDATE SET reads=reads+1, size=size+excluded.size""",
            (task["id"], count, int(hinted)),
        )


def record_driver(receipt):
    with closing(database()) as db, db:
        db.execute(
            "INSERT OR REPLACE INTO drivers VALUES (?,?,?,?,?,?)",
            (
                receipt["id"],
                receipt["taskId"],
                receipt["reads"],
                receipt["readBytes"],
                len(receipt["steps"]),
                int(receipt["hintFirst"]),
            ),
        )


def record(task, attempt):
    with closing(database()) as db, db:
        env = task.get("environment", {})
        db.execute(
            "INSERT OR IGNORE INTO environments VALUES (?,?,?,?,?)",
            (
                task["id"],
                env.get("device"),
                env.get("runtime"),
                env.get("profile"),
                int(task.get("recall", True)),
            ),
        )
        db.execute(
            "INSERT OR REPLACE INTO attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                task["project"],
                task["digest"],
                task["id"],
                attempt["sequence"],
                task["spec"]["name"],
                task["experiment"],
                attempt["status"],
                attempt.get("signature"),
                attempt.get("source"),
                attempt["durationMs"],
                attempt.get("diskHits", 0),
                len(task["edits"]),
                int(attempt["status"] == "verified"),
                int(attempt.get("regressionCleared", False)),
                encode(attempt.get("changedFiles", [])),
                int(attempt.get("hintAvailable", False)),
                attempt["started"],
            ),
        )


def lessons(task):
    if not task["attempts"] or not task.get("recall", True):
        return []
    failure = task["attempts"][-1]
    if failure["status"] != "failed" or not failure.get("signature"):
        return []
    with closing(database()) as db:
        matches = db.execute(
            """SELECT good.files, good.task, good.started FROM attempts AS good
                  JOIN attempts AS bad ON bad.task=good.task AND bad.sequence=1
                  WHERE good.project=? AND good.spec=? AND bad.signature=? AND bad.source=?
                  AND good.regression=1 AND good.task!=?
                  ORDER BY good.started DESC LIMIT 30""",
            (task["project"], task["digest"], failure["signature"], failure["source"], task["id"]),
        ).fetchall()
    counts = Counter(
        path
        for item in matches
        for path in json.loads(item["files"])
        if path in task["spec"]["editable"] + task["spec"].get("creatable", [])
    )
    return [
        {"path": path, "verifiedRepairs": count, "basis": "same baseline, failure and frozen scenarios"}
        for path, count in counts.most_common(4)
    ]


def summarize(project=None, spec=None, *, cohorts=False):
    """Compare like for like. Failed attempts are included; a retry isn't another independent task."""
    with closing(database()) as db:
        rows = db.execute(
            """SELECT * FROM attempts WHERE (? IS NULL OR project=?)
                             AND (? IS NULL OR spec=?) ORDER BY task,sequence""",
            (project, project, spec, spec),
        ).fetchall()
        drivers = {
            r["task"]: r
            for r in db.execute(
                "SELECT task, sum(reads) AS reads, sum(bytes) AS size, sum(steps) AS steps, "
                "max(hint_first) AS hint FROM drivers GROUP BY task"
            )
        }
        # Driver-only receipts from older data roots remain readable without counting new reads twice.
        reads = {**drivers, **{row["task"]: row for row in db.execute("SELECT * FROM source_reads")}}
        environments = {row["task"]: tuple(row)[1:] for row in db.execute("SELECT * FROM environments")}
    groups = {}
    initial = {row["task"]: row["source"] for row in rows if row["sequence"] == 1}
    for row in rows:
        env = environments.get(row["task"], (None, None, None, None))
        cohort = (initial.get(row["task"]), *env) if cohorts else None
        key = (row["project"], row["scenario"], row["spec"], row["experiment"], cohort)
        groups.setdefault(key, {}).setdefault(row["task"], []).append(row)
    results = []
    for (project_id, scenario, digest, experiment, cohort), by_task in groups.items():
        tasks = list(by_task.values())
        n = len(tasks)
        verification = [drivers[k] for k in by_task if k in drivers]
        usage = [reads[k] for k in by_task if k in reads]
        verified = sum(t[-1]["verified"] for t in tasks)
        failed = [t for t in tasks if t[0]["status"] == "failed"]
        results.append(
            {
                "project": project_id,
                "scenario": scenario,
                "digest": digest,
                "experiment": experiment,
                "tasks": n,
                "verified": verified,
                "firstAttemptPass": sum(t[0]["verified"] for t in tasks),
                "blocked": sum(t[-1]["status"] == "blocked" for t in tasks),
                "reproduced": len(failed),
                "fixed": sum(t[-1]["regression"] for t in failed),
                "verifiedRate": round(verified / n, 4),
                "meanAttempts": round(sum(map(len, tasks)) / n, 2),
                "meanDurationMs": round(sum(r["duration"] for t in tasks for r in t) / n),
                "diskHits": sum(r["hits"] for t in tasks for r in t),
                "hintAvailable": sum(any(r["used_hint"] for r in t) for t in tasks),
                "driverTasks": len(verification),
                "driverSteps": sum(r["steps"] for r in verification),
                "sourceReads": sum(r["reads"] for r in usage),
                "sourceBytes": sum(r["size"] for r in usage),
                "hintFirst": sum(r["hint"] for r in usage),
                "repeatedFailures": sum(
                    a["signature"] is not None and a["signature"] == b["signature"]
                    for t in tasks
                    for a, b in zip(t, t[1:])
                ),
            }
        )
        if cohort:
            source, device, runtime, profile, recall = cohort
            results[-1]["cohort"] = {
                "source": source,
                "device": device,
                "runtime": runtime,
                "profile": profile,
                "recall": bool(recall) if recall is not None else None,
            }
    return sorted(
        results,
        key=lambda item: (item["project"], item["scenario"], item["experiment"], encode(item.get("cohort"))),
    )
