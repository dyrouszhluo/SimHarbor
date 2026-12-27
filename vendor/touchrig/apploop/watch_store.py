"""Animation watch arguments, the session's private copies of recordings and their queries."""

import json
import os
import re
import secrets
import stat
from contextlib import contextmanager, suppress

from .session_protocol import REQUEST_LIMIT, SESSION_ID, SessionError, finite, invalid, open_private, private_directory

READS = ("list", "report", "frames", "tree", "compare")
OPERATIONS = ("start", "stop", "status") + READS
FOLDER = "AppLoopWatch"
MAX_BYTES = 8 * 1024 * 1024
KEEP = 20
DEFAULT_DURATION_MS = 15000
_NAME = re.compile(r"([0-9a-f]{32})\.jsonl")
_REASONS = ("stopped", "duration", "limit", "background")
_TEXT = {"type": "string", "minLength": 1, "maxLength": 256}
_ID = {"type": "string", "pattern": "^[a-f0-9]{32}$"}
FIELDS = {
    "operation": {"type": "string", "enum": list(OPERATIONS)},
    "targets": {"type": "array", "maxItems": 8, "items": _TEXT, "default": [],
                "description": "start: accessibility identifiers or class names. Empty records every app window."},
    "durationMs": {"type": "integer", "minimum": 100, "maximum": 15000, "default": DEFAULT_DURATION_MS,
                   "description": "Recording ends itself after this time; trigger the animation before then."},
    "recordingId": {**_ID, "description": "Defaults to the newest recording."},
    "otherRecordingId": _ID,
    "node": {**_TEXT, "description": 'frames: "#12" node id, target, accessibility identifier or class.'},
    "nodes": {"type": "array", "minItems": 2, "maxItems": 2, "items": _TEXT},
    "atMs": {"type": "number", "minimum": 0, "maximum": 2**53 - 1},
    "after": {"type": "integer", "minimum": 0, "maximum": 2**53 - 1},
    "limit": {"type": "integer", "minimum": 1, "maximum": 240},
    "tolerance": {"type": "number", "minimum": 0, "maximum": 100},
}
DESCRIPTION = ("Record a layer subtree frame by frame during an animation (iOS Simulator only), with model and "
               "presentation values. start, trigger the animation, then stop. report summarizes motion; frames needs "
               "node; tree needs atMs; compare needs two nodes. Reads also work after the session ends.")
_ALLOWED = {
    "start": {"targets", "durationMs"}, "stop": {"recordingId"}, "status": {"recordingId"}, "list": set(),
    "report": {"recordingId"}, "frames": {"recordingId", "node", "after", "limit"},
    "tree": {"recordingId", "atMs"},
    "compare": {"recordingId", "otherRecordingId", "nodes", "tolerance"},
}
_REQUIRED = {"frames": "node", "tree": "atMs", "compare": "nodes"}


def _text(value):
    return type(value) is str and bool(value.strip()) and len(value) <= 256 and value.isprintable()


def validate_query(args):
    """Check the operation's arguments and fill the start defaults in place."""
    op = args.get("operation")
    if op not in OPERATIONS:
        raise invalid("operation")
    options = args.keys() - {"sessionId", "operation"}
    if not options <= _ALLOWED[op]:
        raise invalid("watch options")
    if op in _REQUIRED and _REQUIRED[op] not in options:
        raise invalid(_REQUIRED[op])
    if op == "start":
        args.setdefault("targets", [])
        args.setdefault("durationMs", DEFAULT_DURATION_MS)
    for key in args.keys() - {"sessionId", "operation"}:
        value, rule = args[key], FIELDS[key]
        kind = rule["type"]
        if key in ("recordingId", "otherRecordingId"):
            valid = type(value) is str and SESSION_ID.fullmatch(value) is not None
        elif kind == "array":
            valid = (type(value) is list and rule.get("minItems", 0) <= len(value) <= rule["maxItems"]
                     and all(_text(item) for item in value))
        elif kind == "string":
            valid = _text(value)
        else:
            valid = (type(value) is int if kind == "integer" else finite(value)) \
                and rule["minimum"] <= value <= rule["maximum"]
        if not valid:
            raise invalid(key)


def _missing(message="No such recording in this session."):
    return SessionError("WATCH_NOT_FOUND", message, 3)


def _folder(directory):
    return private_directory(directory / "watch", create=True)


def _stored(directory):
    """Recording ids, newest first."""
    folder = directory / "watch"
    try:
        private_directory(folder)
        entries = list(folder.iterdir())
    except FileNotFoundError:
        return []
    found = []
    for path in entries:
        match = _NAME.fullmatch(path.name)
        if match:
            with suppress(FileNotFoundError):
                found.append((path.lstat().st_mtime_ns, match[1]))
    return [identity for _, identity in sorted(found, reverse=True)]


def _open(directory, identity):
    try:
        private_directory(directory / "watch")
        fd = open_private(directory / "watch" / (identity + ".jsonl"))
    except FileNotFoundError:
        raise _missing() from None
    except OSError:
        raise SessionError("UNSAFE_STORAGE", "AppLoop session storage is not private.", 3) from None
    return os.fdopen(fd, "rb")


def _read(directory, identity):
    with _open(directory, identity) as stream:
        data = stream.read(MAX_BYTES + 1)
        meta = os.fstat(stream.fileno())
    if len(data) > MAX_BYTES:
        raise SessionError("UNSAFE_STORAGE", "The stored recording is too large.", 3)
    return data, meta


def _record(line):
    try:
        value = json.loads(line)
    except (ValueError, RecursionError):
        return {}
    return value if type(value) is dict else {}


def _footer(data):
    if not data.endswith(b"\n"):
        return None
    line = data[data.rfind(b"\n", 0, -1) + 1:-1]
    value = _record(line) if len(line) <= 4096 else {}
    return value if value.get("type") == "end" else None


def _number(value):
    return value if type(value) is int and 0 <= value < 2**53 else 0


def _summary(directory, identity):
    data, meta = _read(directory, identity)
    end = data.find(b"\n")
    header = _record(data[:end]) if 0 <= end <= 64 * 1024 else {}
    footer = _footer(data)
    targets = header.get("targets")
    if type(targets) is not list or len(targets) > 8 or not all(_text(item) for item in targets):
        targets = []
    reason = footer.get("reason") if footer else "interrupted"
    return {"recordingId": identity, "targets": targets, "durationMs": _number(header.get("durationMs")),
            "reason": reason if reason in _REASONS else "interrupted",
            # Without a footer every complete line after the header is one changed frame.
            "changedFrames": _number(footer.get("changedFrames")) if footer else max(0, data.count(b"\n") - 1),
            "bytes": len(data), "createdAt": round(meta.st_mtime, 3)}


@contextmanager
def _app_folder(docs, identity):
    # The app owns everything below Documents. Hold directory fds and follow no links.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(docs, flags)
    try:
        meta = os.fstat(parent)
        if identity != (meta.st_dev, meta.st_ino):
            raise OSError("Documents changed")
        fd = os.open(FOLDER, flags, dir_fd=parent)
        try:
            yield fd
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def _take(source, name, folder, finished_only):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source)
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > MAX_BYTES:
            return False
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or finished_only and _footer(data) is None:
        return False
    target = folder / name
    if not os.path.lexists(target):
        pending = folder / ("." + secrets.token_hex(16))
        try:
            out = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(out, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            # Keep the recording's own age for ordering and pruning.
            born = int(getattr(meta, "st_birthtime", meta.st_mtime) * 10**9)
            os.utime(pending, ns=(born, born))
            os.replace(pending, target)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(pending)
    with suppress(FileNotFoundError):
        os.unlink(name, dir_fd=source)
    return True


def collect(directory, docs, docs_identity, *, finished_only=True):
    """Move recordings out of the app container. Unsafe or unreadable files stay where they are."""
    taken = []
    try:
        with _app_folder(docs, docs_identity) as source:
            found = []
            for name in os.listdir(source):
                if _NAME.fullmatch(name):
                    with suppress(OSError):
                        found.append((os.stat(name, dir_fd=source, follow_symlinks=False).st_mtime_ns, name))
            folder = _folder(directory) if found else None
            for _, name in sorted(found, reverse=True)[:KEEP]:
                with suppress(OSError):
                    if _take(source, name, folder, finished_only):
                        taken.append(name[:32])
    except FileNotFoundError:
        return taken
    if taken:
        for identity in _stored(directory)[KEEP:]:
            with suppress(OSError):
                os.unlink(directory / "watch" / (identity + ".jsonl"))
    return taken


def _bounded(result):
    # The worker sends default JSON spacing and escapes; leave room for the envelope.
    if len(json.dumps(result)) > REQUEST_LIMIT - 4096:
        raise SessionError("WATCH_QUERY_INVALID", "The result is too large. Narrow the query or lower limit.", 2)
    return result


def query(directory, args):
    op = args["operation"]
    stored = _stored(directory)
    if op == "list":
        return _bounded({"recordings": [_summary(directory, identity) for identity in stored[:KEEP]]})
    identity = args.get("recordingId") or (stored[0] if stored else None)
    if identity is None:
        raise _missing("This session has no recording.")
    data = _read(directory, identity)[0]
    other = args.get("otherRecordingId")
    second = _read(directory, other)[0] if other else None
    from . import motion
    try:
        recording = motion.load(data)
        if op == "report":
            result = motion.report(recording)
        elif op == "frames":
            options = {key: args[key] for key in ("after", "limit") if key in args}
            result = motion.frames(recording, args["node"], **options)
        elif op == "tree":
            result = motion.tree(recording, args["atMs"])
        else:
            options = {key: args[key] for key in ("tolerance",) if key in args}
            node_a, node_b = args["nodes"]
            result = motion.compare(recording, node_a, motion.load(second) if other else recording, node_b,
                                    **options)
    except motion.MotionError as exc:
        raise SessionError("WATCH_QUERY_INVALID", str(exc), 2) from None
    extra = {"recordingId": identity, **({"otherRecordingId": other} if other else {})}
    return _bounded({**result, **extra})


def _collect_quietly(worker):
    if worker.docs is not None:
        with suppress(OSError, SessionError):
            collect(worker.directory, worker.docs, worker.docs_identity)


def control(worker, args):
    """Run one watch operation in the live session worker."""
    op = args["operation"]
    _collect_quietly(worker)
    if op in READS:
        return query(worker.directory, args)
    stored = _stored(worker.directory)
    if op == "start":
        identity = secrets.token_hex(16)
        params = {"recordingId": identity, "targets": args["targets"], "durationMs": args["durationMs"]}
    else:
        identity = args.get("recordingId") or worker.watch_id or (stored[0] if stored else None)
        if identity is None:
            raise _missing("This session has no recording.")
        params = {"recordingId": identity}
    # Only finished recordings are collected while the session runs.
    if identity in stored:
        footer = _footer(_read(worker.directory, identity)[0]) or {}
        reply = {"recordingId": identity, "state": "finished", "samples": _number(footer.get("samples")),
                 "changedFrames": _number(footer.get("changedFrames"))}
    else:
        if worker.stream is None:
            raise SessionError("SDK_UNAVAILABLE", "No stream for this session.", 3)
        try:
            reply = worker.stream.watch(op, params)
        except SessionError as exc:
            # The app may be recording: keep the id so stop and status can find out.
            if op == "start" and exc.code in ("SDK_NO_RECEIPT", "DEBUGGER_STOPPED"):
                worker.watch_id = identity
                raise SessionError(exc.code, f"{exc} recordingId {identity}: check with status.",
                                   exc.exit_code) from None
            raise
        if op == "start":
            worker.watch_id = identity
    if op != "stop":
        return reply
    _collect_quietly(worker)
    if identity not in _stored(worker.directory):
        raise _missing("The recording stopped but its file is missing or unreadable.")
    return _bounded({**query(worker.directory, {"operation": "report", "recordingId": identity}), **reply})
