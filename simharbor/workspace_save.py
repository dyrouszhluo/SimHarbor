"""Publish a retained agent task without transferring authority to edit its acceptance inputs."""

import uuid

from . import agent, assignment, delivery, devices
from . import workspace_store as store
from .common import encode, locked, now
from .errors import Failure, require
from .workspace import content_digest, source_files, workspace


def summary(task, source):
    last = task["attempts"][-1]
    return {
        "taskId": task["id"],
        "taskDigest": task["digest"],
        "goal": task["spec"]["goal"],
        "source": source,
        "attempts": len(task["attempts"]),
        "regressionCleared": last.get("regressionCleared", False),
        "checks": [{key: check[key] for key in ("scenario", "round", "assertions")} for check in last["checks"]],
    }


def publish(branch, box, fork=None):
    """Require both the verified native source fingerprint and the original workspace parent."""
    with locked(box):
        state = devices.load(box)
        ref = state["config"].get("workspaceRef") or {}
        require(
            ref.get("name") == branch.name
            and ref.get("runId") == state["id"]
            and state["config"].get("mode") == "copy",
            "box retained with workspace run --keep on this branch",
        )
        task = assignment.read_task(state)
        source = delivery.verified(state, task)
        report = summary(task, source)
        changes = assignment.diff(state, task)["files"]
        root = workspace(state)
        prefix = ref.get("subdir") or ""
        prefix = store.relative(prefix) + "/" if prefix else ""
        evidence = {"acceptance.json": encode(report).encode()}
        last = task["attempts"][-1]
        proofs = agent.proofs(last)
        if proofs:
            proof = proofs[-1]
            file = (
                assignment.directory(state)
                / str(last["sequence"])
                / f"{proof['round']}-{proof['scenario']}"
                / "screen.png"
            )
            require(
                file.resolve() == file and file.is_file() and file.stat().st_size <= 10 << 20,
                "acceptance screenshot",
            )
            evidence["screen.png"] = file.read_bytes()
        inputs = {}
        for path in source_files(root):
            require(path.resolve() == path and path.stat().st_nlink == 1, "regular source")
            key = prefix + path.relative_to(root).as_posix()
            inputs[key] = content_digest(path).hex()
        updates = {prefix + path: assignment.source(state, task, path)[1].encode() for path in changes}
        require(delivery.verified(state, task) == source, "consistent verified source")
        with store.connect(write=True) as db:
            base, tree = branch.view(db, ref["revision"])
            run = branch.receipt(db, ref["runId"])
            require(
                run["revision"] == base and run["kind"] == "ios" and run["phase"] == "completed",
                "original iOS run",
            )
            if fork:
                store.unused(db, fork)
                db.execute("INSERT INTO branches VALUES (?,?)", (fork, base))
            elif base != branch.head(db):
                raise Failure(
                    "STALE_WORKSPACE", "Source moved during the task. Use --fork NEW to save it separately.", 3
                )
            for key, body in updates.items():
                tree[store.relative(key)] = store.put(db, body, key in tree and tree[key][2])
            # Include every file in the verified build, including tests and manifests.
            # A different local edit made before task assignment cannot be smuggled in.
            projected = {k: v[0] for k, v in tree.items() if k.startswith(prefix)}
            if inputs != projected:
                raise Failure("WORKSPACE_DIVERGED", "Verified project differs outside the allowed edit set.", 3)
            dest = fork or branch.name
            revision = store.save(db, dest, tree, base, "Verified " + task["spec"]["name"])["revision"]
            key = uuid.uuid4().hex
            blobs = {path: store.put(db, data) for path, data in evidence.items()}
            db.execute(
                "INSERT INTO runs VALUES (?,?,?,'agent',?,'verified',?,?)",
                (key, dest, revision, now(), encode({**report, "files": sorted(updates)}), encode(blobs)),
            )
        return {**store.Workspace(dest).result(key), "name": dest, "parent": base}
