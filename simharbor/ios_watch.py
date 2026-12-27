"""Adapt checkpointed iOS layer streams without modifying the pinned TouchRig reader."""

import secrets

from vendor.touchrig.apploop import motion, watch_store
from vendor.touchrig.apploop.session_protocol import SessionError

from . import watch_format


def _refresh(frame, index):
    motion._need(
        watch_format.numbered(frame, index)
        and frame.get("type") == "frame"
        and "hold" not in frame
        and frame.get("truncated", False) is False,
        "expected a contiguous refresh sequence with complete checkpoints",
    )
    if not frame.pop("full", False):
        return False
    motion._need("set" not in frame and "add" in frame, "expected full layer snapshot")
    removed = frame.get("remove", [])
    motion._need(
        type(removed) is list
        and len(removed) <= motion.MAX_NODES
        and all(type(n) is int and 0 <= n <= 2**31 for n in removed)
        and len(set(removed)) == len(removed)
        and (index or not removed),
        "invalid checkpoint removal",
    )
    return True


def _checkpoint(rec, live, frame):
    """Validate a complete snapshot independently, then update existing node histories."""
    check = motion.Recording(rec.header)
    motion._frame(check, {"i": 0, "type": "frame", "t": frame["t"], "add": frame["add"]}, {})
    gone = live.keys() - check.nodes.keys()
    roots = {n for n in gone if rec.nodes[n].parent not in gone}
    removed = frame.get("remove", [])
    motion._need(set(removed) == roots, "missing or extra checkpoint removal")
    additions, updates = [], []
    for raw in frame["add"]:
        nid = raw["n"]
        if nid not in live:
            additions.append(raw)
            continue
        before, now = rec.nodes[nid], check.nodes[nid]
        motion._need(
            all(getattr(before, key) == getattr(now, key) for key in ("parent", "cls", "target", "ctx")),
            "checkpoint changed layer identity",
        )
        # Checkpoint values include defaults implicitly. An omitted transform or
        # opacity at the checkpoint must reset a previous non-default value.
        model, shown = now.states[-1]
        update = {"n": nid, "a": raw.get("a", [])}
        if before.states[-1] != (model, shown):
            update["m"] = _values(model)
            update["q"] = None if shown is None else _values(shown)
        updates.append(update)
    frame.update(add=additions, set=updates)


def _values(fields):
    return {key: list(v) if type(v) is tuple else v for key, v in fields.items()}


def _header(header):
    motion._need(type(header["version"]) is int and header["version"] == 2, "expected v2 recording")
    region = header.pop("region", watch_format.WINDOW)
    motion._need(watch_format.valid_region(region), "invalid sampling region")
    rec = motion.Recording(motion._header(dict(header, version=1)))
    rec.header.update(version=2, region=region)
    return rec


def seek(data, index):
    """Read the state at a zero-based refresh in a validated v2 recording.

    Finding line offsets still scans bytes. Only the nearest checkpoint and
    up to 29 deltas need parsing. Original times are retained, indices local.
    """
    motion._need(type(data) is bytes and len(data) <= motion.MAX_BYTES, "expected bounded recording")
    motion._integer(index, 0, motion.MAX_SAMPLES - 1)
    try:
        start = watch_format.checkpoint(index)
        rows = data.split(b"\n", index + 2)
        motion._need(len(rows) == index + 3, "missing complete refresh")
        rec = _header(motion._parse(rows[0]))
        live = {}
        for i in range(start, index + 1):
            row = motion._parse(rows[i + 1])
            # Removals at the initial checkpoint refer to the preceding interval.
            # Only load() can verify membership there without breaking the seek bound.
            removed = row.pop("remove", []) if _refresh(row, i) else []
            row["i"] -= start
            motion._frame(rec, row, live)
            motion._need(live.keys().isdisjoint(removed), "removed layer in checkpoint")
        rec.times = [point[1] for point in rec.points]
        return rec
    except motion.MotionError:
        raise
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError, IndexError):
        raise motion.MotionError("invalid checkpoint seek") from None


def load(data):
    """Read legacy recordings too. Do not synthesize frames across a gap."""
    motion._need(type(data) is bytes and len(data) <= motion.MAX_BYTES, "expected bounded recording")
    try:
        header = motion._parse(data.partition(b"\n")[0])
        motion._need(type(header) is dict, "missing header")
        if header.get("version") != 2:
            return motion.load(data)
        rec = _header(header)
        live = {}
        lines = data.split(b"\n", motion.MAX_SAMPLES + 3)
        # Incomplete final lines cannot establish completion.
        for line in lines[1:-1]:
            row = motion._parse(line)
            motion._need(rec.footer is None and type(row) is dict, "unexpected recording row")
            index = len(rec.lines)
            if row.get("type") == "end":
                motion._need(row["samples"] == index and row["changedFrames"] <= index, "sample count")
                motion._footer(rec, row)
                continue
            if _refresh(row, index):
                _checkpoint(rec, live, row)
            motion._frame(rec, row, live)
        motion._need(not lines[-1] or rec.footer is None, "data after recording end")
        rec.times = [point[1] for point in rec.points]
        return rec
    except motion.MotionError:
        raise
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError, IndexError):
        raise motion.MotionError("invalid checkpoint recording") from None


def query(directory, args):
    op = args["operation"]
    if op == "list":
        return watch_store.query(directory, args)
    key = args.get("recordingId") or next(iter(watch_store._stored(directory)), None)
    if not key:
        raise watch_store._missing()

    def read(identity):
        rec = load(watch_store._read(directory, identity)[0])
        motion._need(rec.recording_id == identity, "recording identity")
        return rec

    try:
        rec = read(key)
        if op == "report":
            result = motion.report(rec)
        elif op == "frames":
            result = motion.frames(rec, args["node"], after=args.get("after", -1), limit=args.get("limit", 60))
        elif op == "tree":
            result = motion.tree(rec, args["atMs"])
        else:
            other = args.get("otherRecordingId")
            a, b = args["nodes"]
            result = motion.compare(
                rec, a, read(other) if other else rec, b, tolerance=args.get("tolerance", 0.5)
            )
            if other:
                result["otherRecordingId"] = other
        if rec.header["version"] == 2:
            result.update(recordingVersion=2, keyframeInterval=watch_format.INTERVAL, region=rec.header["region"])
        return watch_store._bounded({**result, "recordingId": key})
    except motion.MotionError as exc:
        raise SessionError("WATCH_QUERY_INVALID", str(exc), 2) from None


def control(worker, args):
    """Use upstream transport, private collection, retention and status semantics."""
    op = args["operation"]
    if op == "status" or (op == "start" and "region" not in args):
        return watch_store.control(worker, args)
    watch_store._collect_quietly(worker)
    if op in watch_store.READS:
        return query(worker.directory, args)
    if op == "start":
        key = secrets.token_hex(16)
        params = {k: args[k] for k in ("targets", "durationMs", "region")}
        try:
            reply = worker.stream.watch("start", dict(params, recordingId=key))
        except SessionError as exc:
            if exc.code in ("SDK_NO_RECEIPT", "DEBUGGER_STOPPED"):
                worker.watch_id = key
                raise SessionError(exc.code, f"Check watch status for {key}.", exc.exit_code) from None
            raise
        worker.watch_id = key
        return reply
    stored = watch_store._stored(worker.directory)
    key = args.get("recordingId") or worker.watch_id or next(iter(stored), None)
    if key is None:
        raise watch_store._missing()
    if key not in stored:
        worker.stream.watch("stop", {"recordingId": key})
        watch_store._collect_quietly(worker)
    report = query(worker.directory, {"operation": "report", "recordingId": key})
    return watch_store._bounded({**report, "state": "finished"})
