"""Content-addressed sync and three-way merges for the existing Workspace database."""

import difflib
import hashlib
import re
import unicodedata

from . import workspace_store as store
from .common import parse_json
from .errors import Failure, require


def init():
    # Second parents are merge ancestry only. They never grant read access to source history.
    with store.connect(write=True) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS merge_parents(
               revision TEXT PRIMARY KEY REFERENCES revisions(id),
               source TEXT NOT NULL REFERENCES revisions(id))"""
        )


def _digest(value):
    require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "lowercase SHA-256")


def _record(digest, size):
    _digest(digest)
    require(type(size) is int and 0 <= size <= store.FILE_LIMIT, "file size up to 32 MiB")


def _tree(files):
    require(type(files) is dict and len(files) <= store.MAX_FILES, "workspace manifest")
    objects = {}
    for path, record in files.items():
        require(
            type(path) is str and path.isprintable() and all(len(p.encode()) <= 255 for p in path.split("/")),
            "portable path components",
        )
        require(type(record) is list and len(record) == 3 and type(record[2]) is bool, "file record")
        digest, size, _ = record
        _record(digest, size)
        require(objects.setdefault(digest, size) == size, "one size per object")
    store.check_tree(files)
    return objects


def _missing(db, objects):
    absent = []
    for digest, size in objects.items():
        row = db.execute("SELECT length(body) FROM objects WHERE digest=?", (digest,)).fetchone()
        if row is None:
            absent.append(digest)
            continue
        store.get(db, [digest, row[0]])
        require(row[0] == size, "object size matching its content")
    return absent


def missing(objects):
    require(type(objects) is dict and len(objects) <= store.MAX_FILES, "object inventory")
    for digest, size in objects.items():
        _record(digest, size)
    require(sum(objects.values()) <= store.TOTAL_LIMIT, "workspace up to 128 MiB")
    with store.connect() as db:
        return {"missing": _missing(db, objects)}


def store_object(digest, body):
    require(type(body) is bytes, "object bytes")
    _record(digest, len(body))
    if hashlib.sha256(body).hexdigest() != digest:
        raise Failure("DIGEST_MISMATCH", "Upload does not match its SHA-256.")
    with store.connect(write=True) as db:
        if not db.execute("INSERT OR IGNORE INTO objects VALUES (?,?)", (digest, body)).rowcount:
            store.get(db, [digest, len(body)])
    return {"sha256": digest, "bytes": len(body)}


def _pinned(db, name, expected):
    if store.Workspace(name).head(db) != expected:
        raise Failure("STALE_WORKSPACE", "HEAD changed. Refresh pinned revisions before retrying.", 3)


def _files(db, revision):
    return parse_json(db.execute("SELECT manifest FROM revisions WHERE id=?", (revision,)).fetchone()[0])


def _note(note):
    require(type(note) is str and len(note.encode(errors="replace")) <= 4096, "note up to 4 KiB")
    require(not re.search(r"[\ud800-\udfff]", note), "UTF-8 note")


def create(name, files, base=None, note="Imported project"):
    _note(note)
    objects = _tree(files)
    require(files, "at least one source file")
    with store.connect(write=True) as db:
        if base is None:
            store.unused(db, name)
        else:
            _pinned(db, name, base)
        if _missing(db, objects):
            raise Failure("OBJECT_MISSING", "Upload all missing files before saving.", 3)
        return store.save(db, name, files, base, note)


def manifest(name, at=None):
    with store.connect() as db:
        revision, files = store.Workspace(name).view(db, at)
        _tree(files)
        return {"name": name, "revision": revision, "files": files}


def read_object(name, at, digest):
    _digest(digest)
    require(type(at) is str and at, "pinned workspace revision")
    with store.connect() as db:
        _, files = store.Workspace(name).view(db, at)
        for record in files.values():
            if record[0] == digest:
                return store.get(db, record)
        raise Failure("OBJECT_MISSING", "No such file at this revision.", 3)


def list_workspaces():
    with store.connect() as db:
        rows = db.execute(
            """SELECT name, head AS revision, created, manifest FROM branches
               JOIN revisions ON revisions.id=branches.head ORDER BY name"""
        )
        workspaces = []
        for name, revision, created, data in rows:
            files = parse_json(data)
            workspaces.append(
                {
                    "name": name,
                    "revision": revision,
                    "created": created,
                    "files": len(files),
                    "bytes": sum(r[1] for r in files.values()),
                }
            )
        return {"workspaces": workspaces}


def stats():
    with store.connect() as db:
        return dict(
            db.execute(
                """SELECT (SELECT count(*) FROM branches) AS workspaces,
                      (SELECT count(*) FROM revisions) AS revisions,
                      count(*) AS objects, coalesce(sum(length(body)),0) AS bytes FROM objects"""
            ).fetchone()
        )


def _ancestor(db, base, at):
    parents = {}

    def history(head):
        seen = set()
        todo = [head]
        while todo:
            current = todo.pop()
            if current in seen:
                continue
            seen.add(current)
            if current not in parents:
                row = db.execute(
                    """SELECT parent, source FROM revisions
                       LEFT JOIN merge_parents ON revision=id WHERE id=?""",
                    (current,),
                ).fetchone()
                parents[current] = [p for p in row if p is not None]
            todo.extend(parents[current])
        return seen

    common = history(base) & history(at)
    if not common:
        raise Failure("UNRELATED_WORKSPACES", "Merge requires a shared revision.", 3)
    # Every parent of a common ancestor is also common. Keep only maximal elements.
    best = common - {p for current in common for p in parents[current]}
    if len(best) != 1:
        raise Failure("AMBIGUOUS_ANCESTOR", "Multiple merge bases. Reconcile the branches explicitly.", 3)
    return best.pop()


def _edits(old, new):
    """Refuse alignments that shift when identical lines are matched from the opposite end."""

    def spans(a, b):
        return [
            (i, j, m, n) for op, i, j, m, n in difflib.SequenceMatcher(None, a, b).get_opcodes() if op != "equal"
        ]

    forward = spans(old, new)
    reverse = spans(old[::-1], new[::-1])
    if forward != [(len(old) - j, len(old) - i, len(new) - n, len(new) - m) for i, j, m, n in reversed(reverse)]:
        return None
    # Longest-match alignment can still choose the same copy of a repeated run
    # in both directions. A deletion/insertion that can slide one line is ambiguous.
    for i, j, m, n in forward:
        if i != j and m != n:
            continue
        seq, start, end = (old, i, j) if i != j else (new, m, n)
        if (start and seq[start - 1] == seq[end - 1]) or (end < len(seq) and seq[start] == seq[end]):
            return None
    return [(i, j, new[m:n]) for i, j, m, n in forward]


def _merge_text(db, ancestor, target, source):
    lines = []
    for record in (ancestor, target, source):
        if record[1] > store.TEXT_LIMIT:
            return None
        data = store.get(db, record)
        try:
            data.decode("utf-8")
        except UnicodeError:
            return None
        if re.search(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", data) or data.count(b"\n") + data.count(b"\r") > 4000:
            return None
        lines.append(data.splitlines(keepends=True))
    old, left, right = lines
    ours, theirs = _edits(old, left), _edits(old, right)
    if ours is None or theirs is None:
        return None
    output = []
    cursor = 0
    previous = None
    for change in sorted(ours + theirs):
        if change == previous:
            continue
        start, end, replacement = change
        # An insertion at a modified boundary has no unambiguous position.
        if start < cursor or (previous and start == cursor and (start == end or previous[0] == cursor)):
            return None
        output.extend(old[cursor:start])
        output.extend(replacement)
        cursor = end
        previous = change
    return b"".join(output + old[cursor:])


def _combine(db, old, left, right, pending):
    if old is None or left is None or right is None:
        return None  # divergent creations or delete versus edit
    mode = left[2] if right[2] == old[2] else right[2]
    if left[0] == old[0]:
        return [*right[:2], mode]
    if right[0] in (left[0], old[0]):
        return [*left[:2], mode]
    body = _merge_text(db, old, left, right)
    if body is None:
        return None
    digest = hashlib.sha256(body).hexdigest()
    pending[digest] = body
    return [digest, len(body), mode]


def _collisions(files):
    """Report all paths involved in case, normalization or file/directory collisions."""
    seen = {}
    conflicts = set()

    def prefixes(path):
        parts = path.split("/")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            yield unicodedata.normalize("NFC", prefix).casefold(), (prefix, i == len(parts))

    for path in files:
        for key, signature in prefixes(path):
            if seen.setdefault(key, signature) != signature:
                conflicts.add(key)
    if conflicts:
        for path in files:
            if any(k in conflicts for k, _ in prefixes(path)):
                yield path


def merge(name, source, base, at, preview=False, note=""):
    require(type(preview) is bool and name != source, "preview flag and distinct branches")
    _note(note)
    # Compare immutable snapshots without blocking writers, including worker heartbeats.
    with store.connect() as db:
        _pinned(db, name, base)
        _pinned(db, source, at)
        ancestor = _ancestor(db, base, at)
        target, incoming, original = (_files(db, rev) for rev in (base, at, ancestor))
        result = target.copy()
        pending = {}
        conflicts = set()
        for path in original.keys() | incoming.keys():
            old, left, right = original.get(path), target.get(path), incoming.get(path)
            if right == old or left == right:
                continue
            if old != left:
                right = _combine(db, old, left, right, pending)
                if right is None:
                    conflicts.add(path)
                    continue
            if right is None:
                del result[path]
            else:
                result[path] = right
        conflicts.update(_collisions(result))
        changed = sorted(p for p in result.keys() | target.keys() if result.get(p) != target.get(p))
        report = {
            "name": name,
            "revision": base,
            "source": source,
            "at": at,
            "base": base,
            "ancestor": ancestor,
            "paths": changed,
            "conflicts": sorted(conflicts),
            "merged": False,
        }
        if conflicts:
            if preview:
                return report
            raise Failure("MERGE_CONFLICT", "Resolve conflicting paths before merging.", 3, **report)
        objects = _tree(result)
        for digest, size in objects.items():
            if digest not in pending:
                store.get(db, [digest, size])
        if preview or ancestor == at:
            return report
    with store.connect(write=True) as db:
        _pinned(db, name, base)
        _pinned(db, source, at)
        # Even identical tips need an ancestry edge, or a later edit can be misclassified.
        for body in pending.values():
            record = store.put(db, body)
            store.get(db, record)
        revision = store.save(db, name, result, base, note or f"Merge {source}")["revision"]
        db.execute("INSERT INTO merge_parents VALUES (?,?)", (revision, at))
        return {**report, "revision": revision, "merged": True}
