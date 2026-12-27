"""Device-independent workspaces. A branch head, its file manifest and note advance atomically."""

import difflib
import fnmatch
import hashlib
import os
import sqlite3
import stat
import time
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path

from .common import atomic, checked_name, encode, home, mkdir, new_directory, now, parse_json
from .errors import Failure, require
from .workspace import EXCLUDES, check_project_location, source_directory

TEXT_LIMIT = 1 << 20
FILE_LIMIT = 32 << 20
TOTAL_LIMIT = 128 << 20
MAX_FILES = 10000
SKIP = (
    *EXCLUDES,
    "*.pem",
    "*.cer",
    "*.jks",
    "*.keystore",
    "*.simharbor-backup.gz",
    "*.pfx",
    "local.properties",
    "gradle.properties.local",
    "credentials.json",
    "google-services.json",
    "GoogleService-Info.plist",
    "dist",
)
DOTFILES = {".bazelversion", ".bazelrc", ".bazelignore", ".gitignore", ".gitattributes", ".swift-version"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS objects(digest TEXT PRIMARY KEY, body BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS revisions(
 id TEXT PRIMARY KEY, parent TEXT REFERENCES revisions(id),
 created TEXT NOT NULL, note TEXT NOT NULL, manifest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS branches(
 name TEXT PRIMARY KEY, head TEXT NOT NULL REFERENCES revisions(id));
CREATE TABLE IF NOT EXISTS runs(
 id TEXT PRIMARY KEY, branch TEXT NOT NULL REFERENCES branches(name),
 revision TEXT NOT NULL REFERENCES revisions(id), kind TEXT NOT NULL,
 created TEXT NOT NULL, phase TEXT NOT NULL, result TEXT, artifacts TEXT);
CREATE INDEX IF NOT EXISTS branch_runs ON runs(branch,created);
"""


@contextmanager
def connect(*, write=False):
    folder = mkdir(mkdir(home()) / "workspaces")
    location = folder / "state.sqlite"
    require(not location.is_symlink() and folder.stat().st_mode & 0o077 == 0, "private workspace storage")
    fd = os.open(location, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid(), "workspace database"
        )
        if info.st_mode & 0o077:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    try:
        db = sqlite3.connect(location, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if not db.execute("PRAGMA user_version").fetchone()[0]:
                db.executescript("PRAGMA journal_mode=WAL;\n" + SCHEMA + "\nPRAGMA user_version=1;")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()
    except sqlite3.Error as exc:
        raise Failure("STATE_IO", "Workspace transaction failed. Check free space and local storage.", 4) from exc


def permitted(part):
    return (
        (not part.startswith(".") or part in DOTFILES)
        and source_directory(part)
        and not any(fnmatch.fnmatchcase(part.casefold(), pat.casefold()) for pat in SKIP)
    )


def relative(path):
    require(
        type(path) is str
        and path.isprintable()
        and 0 < len(path.encode()) <= 512
        and "\\" not in path
        and all(part and permitted(part) for part in path.split("/")),
        "workspace-relative path without private or generated components",
    )
    return path


def check_tree(manifest, *, portable=True):
    require(len(manifest) <= MAX_FILES, "at most 10,000 files")
    require(sum(m[1] for m in manifest.values()) <= TOTAL_LIMIT, "workspace up to 128 MiB")
    # Protect a checkout onto case-insensitive and normalization-insensitive macOS volumes.
    seen = {}
    for name in manifest:
        parts = relative(name).split("/")
        if portable:
            require(all(len(part.encode()) <= 255 for part in parts), "portable path components")
        for i in range(1, len(parts) + 1):
            part = "/".join(parts[:i])
            key = unicodedata.normalize("NFC", part).casefold()
            signature = (part, i == len(parts))
            require(seen.setdefault(key, signature) == signature, "unique file and directory names")


def put(db, body, executable=False):
    require(len(body) <= FILE_LIMIT, "workspace file up to 32 MiB")
    digest = hashlib.sha256(body).hexdigest()
    db.execute("INSERT OR IGNORE INTO objects VALUES (?,?)", (digest, body))
    return [digest, len(body), bool(executable)]


def get(db, record):
    row = db.execute("SELECT body FROM objects WHERE digest=?", (record[0],)).fetchone()
    if not row or len(row[0]) != record[1] or hashlib.sha256(row[0]).hexdigest() != record[0]:
        raise Failure("CORRUPT_OBJECT", "Workspace content failed its integrity check.", 4)
    return row[0]


def save(db, name, manifest, base, note):
    require(type(note) is str and len(note.encode()) <= 4096, "checkpoint note up to 4 KiB")
    check_tree(manifest)
    rev = uuid.uuid4().hex
    db.execute(
        "INSERT INTO revisions VALUES (?,?,?,?,?)",
        (rev, base, now(), note, encode(dict(sorted(manifest.items())))),
    )
    if base is None:
        db.execute("INSERT INTO branches VALUES (?,?)", (name, rev))
    elif not db.execute("UPDATE branches SET head=? WHERE name=? AND head=?", (rev, name, base)).rowcount:
        raise Failure("STALE_WORKSPACE", "HEAD changed. Read it again or fork the original revision.", 3)
    return {"name": name, "revision": rev, "parent": base, "files": len(manifest)}


def unused(db, name):
    if db.execute("SELECT 1 FROM branches WHERE name=?", (checked_name(name),)).fetchone():
        raise Failure("ALREADY_EXISTS", "Choose an unused workspace name.")


def scan(root, exclude=()):
    """Use identical filters and stability checks when importing or auditing a materialized tree."""
    count = 0
    size = 0

    def error(exc):
        raise exc

    for base, dirs, files in os.walk(root, onerror=error):
        for part in [*dirs, *files]:
            file = Path(base) / part
            key = file.relative_to(root).as_posix()
            is_dir = part in dirs
            if not permitted(part) or any(fnmatch.fnmatchcase(key, p) for p in exclude):
                if is_dir:
                    dirs.remove(part)
                continue
            require(not file.is_symlink(), f"exclude symlink {key} explicitly")
            if is_dir:
                continue
            info = file.lstat()
            require(
                stat.S_ISREG(info.st_mode) and info.st_size <= FILE_LIMIT, f"regular file up to 32 MiB: {key}"
            )
            with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
                content = src.read(FILE_LIMIT + 1)
                after = os.fstat(src.fileno())
            require(
                os.path.samestat(info, after)
                and info.st_mtime_ns == after.st_mtime_ns
                and len(content) == info.st_size,
                "stable source during import",
            )
            size += len(content)
            require(size <= TOTAL_LIMIT and count < MAX_FILES, "workspace up to 128 MiB and 10,000 files")
            count += 1
            yield relative(key), content, bool(info.st_mode & 0o111)


def initialize(name, project, exclude=()):
    root = Path(project).expanduser().resolve(strict=True)
    require(root.is_dir(), "project directory")
    check_project_location(root)
    with connect(write=True) as db:
        unused(db, name)
        tree = {key: put(db, data, executable) for key, data, executable in scan(root, exclude)}
        require(tree, "at least one source file")
        return save(db, name, tree, None, "Imported project")


def revisions(db, name, limit=None):
    cursor = db.execute(
        """
        WITH RECURSIVE ancestors(id,depth) AS (
          SELECT head,0 FROM branches WHERE name=?
          UNION ALL SELECT parent,a.depth+1 FROM revisions r JOIN ancestors a ON a.id=r.id WHERE parent IS NOT NULL)
        SELECT r.id AS revision,r.parent,r.created,r.note FROM ancestors a JOIN revisions r ON a.id=r.id
        ORDER BY a.depth LIMIT ?""",
        (name, limit or -1),
    )
    return [dict(row) for row in cursor]


class Workspace:
    def __init__(self, name):
        self.name = checked_name(name)

    def head(self, db):
        row = db.execute("SELECT head FROM branches WHERE name=?", (self.name,)).fetchone()
        if row is None:
            raise Failure("WORKSPACE_MISSING", "Initialize this workspace first.", 3)
        return row[0]

    def view(self, db, at=None):
        head = self.head(db)
        if at is not None and at != head and not any(item["revision"] == at for item in revisions(db, self.name)):
            raise Failure("REVISION_MISSING", "No such revision in this branch's history.", 3)
        revision = head if at is None else at
        manifest = db.execute("SELECT manifest FROM revisions WHERE id=?", (revision,)).fetchone()[0]
        return revision, parse_json(manifest)

    def status(self):
        with connect() as db:
            rev, tree = self.view(db)
            return {
                "name": self.name,
                "revision": rev,
                "files": len(tree),
                "bytes": sum(record[1] for record in tree.values()),
                "uniqueBytes": sum({r[0]: r[1] for r in tree.values()}.values()),
                "computeRequired": False,
            }

    def history(self):
        with connect() as db:
            return {"name": self.name, "revision": self.head(db), "history": revisions(db, self.name, 100)}

    def files(self, at=None, prefix="", offset=0):
        require(offset >= 0, "nonnegative offset")
        with connect() as db:
            rev, tree = self.view(db, at)
        names = [p for p in tree if p.startswith(prefix)]
        return {
            "revision": rev,
            "files": names[offset : offset + 200],
            "total": len(names),
            "next": offset + 200 if len(names) > offset + 200 else None,
        }

    def text(self, db, tree, path):
        if relative(path) not in tree:
            raise Failure("FILE_MISSING", "File not present at this revision.", 3)
        require(tree[path][1] <= TEXT_LIMIT, "text file up to 1 MiB")
        try:
            return get(db, tree[path]).decode("utf-8")
        except UnicodeError:
            raise Failure("BINARY_FILE", "Use checkout to read binary assets.") from None

    def read(self, path, at=None, offset=0):
        with connect() as db:
            rev, tree = self.view(db, at)
            text = self.text(db, tree, path)
        require(0 <= offset <= len(text), "text offset")
        end = offset + 32000
        return {"revision": rev, "path": path, "text": text[offset:end], "next": end if end < len(text) else None}

    def diff(self, path, base=None, at=None):
        """Compare one authorized path. Never reveal other edits or checkpoint text."""
        relative(path)
        with connect() as db:
            rev, current = self.view(db, at)
            if base is None:
                base = db.execute("SELECT parent FROM revisions WHERE id=?", (rev,)).fetchone()[0]
            previous = self.view(db, base)[1] if base else {}
            result = {"path": path, "base": base, "revision": rev}
            if previous.get(path) == current.get(path):
                return {**result, "changed": False, "patch": "", "truncated": False}
            before, after = previous.get(path), current.get(path)
            result.update(
                changed=True, previousBytes=before[1] if before else None, bytes=after[1] if after else None
            )

            def lines(tree):
                return self.text(db, tree, path).splitlines(keepends=True) if path in tree else []

            if max(result["bytes"] or 0, result["previousBytes"] or 0) > TEXT_LIMIT:
                return {**result, "patch": None, "reason": "TOO_LARGE"}
            try:
                old, new = lines(previous), lines(current)
            except Failure as exc:
                if exc.code != "BINARY_FILE":
                    raise
                return {**result, "patch": None, "reason": exc.code}
        # Bound expensive sequence matching. The paged read operation remains available.
        if len(old) + len(new) > 8000:
            return {**result, "patch": None, "reason": "TOO_MANY_LINES"}
        delta = difflib.unified_diff(
            old, new, "a/" + path if before else "/dev/null", "b/" + path if after else "/dev/null"
        )
        patch = "".join(s if s.endswith("\n") else s + "\n\\ No newline at end of file\n" for s in delta)
        return {**result, "patch": patch[:32000], "truncated": len(patch) > 32000}

    def write_many(self, base, changes, note=""):
        require(type(changes) is dict and 1 <= len(changes) <= 64, "one to 64 UTF-8 files")
        return self.commit(base, changes, note)

    def commit(self, base, changes, note=""):
        with connect(write=True) as db:
            rev, tree = self.view(db)
            if rev != base:
                raise Failure("STALE_WORKSPACE", "HEAD changed. Read it again or fork the original revision.", 3)
            for path, text in changes.items():
                require(type(text) is str and len(text.encode()) <= TEXT_LIMIT, "UTF-8 up to 1 MiB")
                executable = path in tree and tree[path][2]
                tree[relative(path)] = put(db, text.encode(), executable)
            return save(db, self.name, tree, base, note)

    def edit(self, base, path, before, after, note=""):
        with connect() as db:
            _, tree = self.view(db, base)
            text = self.text(db, tree, path)
        if not before or before == after or text.find(before) < 0 or text.find(before) != text.rfind(before):
            raise Failure("PATCH_AMBIGUOUS", "Use one exact, unambiguous replacement.")
        return self.commit(base, {path: text.replace(before, after, 1)}, note)

    def fork(self, destination, at=None, from_run=None):
        with connect(write=True) as db:
            unused(db, destination)
            if from_run:
                require(at is None, "choose --at or --from-run")
                row = self.receipt(db, from_run)
                require(row["kind"] == "docker" and row["phase"] == "completed", "completed Docker run")
                at = row["revision"]
            rev, tree = self.view(db, at)
            db.execute("INSERT INTO branches VALUES (?,?)", (destination, rev))
            if from_run:
                for key, record in parse_json(row["artifacts"]).items():
                    tree[key] = [*record[:2], bool(key in tree and tree[key][2])]
                rev = save(db, destination, tree, rev, f"Forked with outputs of {from_run}")["revision"]
            return {"name": destination, "revision": rev, "forkedFrom": self.name, "copiedBytes": 0}

    def materialize(self, dest, at=None):
        with connect() as db:
            rev, tree = self.view(db, at)
            check_tree(tree)
            for path, entry in tree.items():
                file = dest / relative(path)
                file.parent.mkdir(parents=True, exist_ok=True)
                with file.open("xb") as stream:
                    stream.write(get(db, entry))
                file.chmod(0o700 if entry[2] else 0o600)
        return rev

    def checkout(self, destination, at=None):
        dest = Path(destination).expanduser().absolute()
        check_project_location(dest.resolve())
        with new_directory(dest) as stage:
            rev = self.materialize(stage, at)
        return {"name": self.name, "revision": rev, "destination": str(dest)}

    def begin(self, kind, at=None):
        with connect(write=True) as db:
            revision, _ = self.view(db, at)
            identity = uuid.uuid4().hex
            db.execute(
                "INSERT INTO runs VALUES (?,?,?,?,?,'running',NULL,NULL)",
                (identity, self.name, revision, kind, now()),
            )
        return identity, revision

    @contextmanager
    def running(self, kind, at=None):
        """Do not discard a committed result if the subsequent read-back is interrupted."""
        key, rev = self.begin(kind, at)
        started = time.monotonic()
        try:
            yield key, rev
        except BaseException as exc:
            reason = exc.code if isinstance(exc, Failure) else type(exc).__name__
            body = encode({"error": reason, "elapsedMs": round((time.monotonic() - started) * 1000)})
            with connect(write=True) as db:
                db.execute(
                    "UPDATE runs SET phase='blocked',result=?,artifacts='{}' WHERE id=? AND branch=? AND phase='running'",
                    (body, key, self.name),
                )
            raise

    def finish(self, run_id, report, artifacts):
        with connect(write=True) as db:
            stored = {relative(key): put(db, data) for key, data in artifacts.items()}
            require(
                db.execute(
                    "UPDATE runs SET phase=?,result=?,artifacts=? WHERE id=? AND branch=? AND phase='running'",
                    (report["phase"], encode(report), encode(stored), run_id, self.name),
                ).rowcount,
                "pending run",
            )
        return self.result(run_id)

    def runs(self):
        with connect() as db:
            rev = self.head(db)
            rows = db.execute(
                "SELECT id AS runId,revision,kind,created,phase FROM runs WHERE branch=? ORDER BY rowid DESC LIMIT 50",
                (self.name,),
            )
            return {
                "name": self.name,
                "revision": rev,
                "runs": [{**dict(r), "current": r["revision"] == rev} for r in rows],
            }

    def receipt(self, db, run_id):
        row = db.execute("SELECT * FROM runs WHERE id=? AND branch=?", (run_id, self.name)).fetchone()
        if not row:
            raise Failure("RUN_MISSING", "No such run in this workspace.", 3)
        return row

    def evidence(self, run_id, key):
        with connect() as db:
            row = self.receipt(db, run_id)
            require(
                (row["kind"] in ("ios", "android", "agent") and key in ("screen.png", "touchrig.json"))
                or (row["kind"] == "harmony" and key == "screen.png")
                or (row["kind"] == "cutleaf" and key in ("ios.png", "android.png", "touchrig.json")),
                "native evidence",
            )
            files = parse_json(row["artifacts"] or "{}")
            require(key in files and files[key][1] <= 10 << 20, "available native evidence up to 10 MiB")
            return row["revision"], get(db, files[key])

    def result(self, run_id, artifact=None, out=None):
        require((artifact is None) == (out is None), "both --artifact and --out")
        with connect() as db:
            row = self.receipt(db, run_id)
            stored = parse_json(row["artifacts"] or "{}")
            if artifact is not None:
                require(artifact in stored, "saved artifact")
                atomic(Path(out).expanduser(), get(db, stored[artifact]), exclusive=True)
            return {
                **parse_json(row["result"] or "{}"),
                "runId": run_id,
                "kind": row["kind"],
                "revision": row["revision"],
                "current": self.head(db) == row["revision"],
                "phase": row["phase"],
                "artifacts": {k: {"sha256": v[0], "bytes": v[1]} for k, v in stored.items()},
            }

    def apply(self, run_id, base, path):
        with connect(write=True) as db:
            row = self.receipt(db, run_id)
            require(row["kind"] == "docker" and row["phase"] == "completed", "completed Docker run")
            if base != row["revision"] or self.head(db) != base:
                raise Failure(
                    "STALE_WORKSPACE", "The source moved. Fork the run revision instead of overwriting HEAD.", 3
                )
            outputs = parse_json(row["artifacts"])
            require(path and set(path) <= outputs.keys(), "explicit output paths only")
            _, tree = self.view(db, base)
            for key in path:
                tree[key] = [*outputs[key][:2], bool(key in tree and tree[key][2])]
            return save(db, self.name, tree, base, f"Applied outputs of {run_id}")
