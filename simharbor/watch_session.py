"""One bounded observation at a time, serialized by the platform instance lock."""

import contextvars
import os
import re
import secrets
import tempfile
import time
from pathlib import Path

from vendor.touchrig.apploop.session_protocol import SESSION_ID, digest, open_private, private_directory

from . import animation
from .common import parse_json, write_json
from .errors import Failure, require

_REQUEST = "simharbor-watch-request.json"
_RESPONSE = "simharbor-watch-response.json"
# Optional timing bracket for a co-recorded screen. Exclude setup, probe status and file cleanup.
start_interval = contextvars.ContextVar("watch_start_interval", default=None)


def _read(path):
    try:
        with os.fdopen(open_private(path), "rb") as file:
            return parse_json(file.read(512 * 1024))
    except FileNotFoundError:
        return None


def _control(probe, folder, request):
    token = secrets.token_hex(16)
    with tempfile.TemporaryDirectory(dir=folder) as td:
        path = Path(td)
        write_json(path / "send", {**request, "token": token})
        probe.remove(_REQUEST, _RESPONSE)
        try:
            before = time.monotonic()
            probe.send(_REQUEST, path / "send")
            deadline = time.monotonic() + 3
            try:
                while not probe.exists(_RESPONSE, 4096):
                    if time.monotonic() >= deadline:
                        raise Failure("WATCH_NO_RECEIPT", "No Animation Watch receipt. Check status.", 3)
                    time.sleep(0.08)
                interval = start_interval.get()
                if request["operation"] == "start" and interval is not None:
                    interval[:] = [before, time.monotonic()]
                probe.receive(_RESPONSE, path / "reply")
                reply = parse_json((path / "reply").read_bytes())
            except Failure as error:
                error.details["written"] = "unknown"
                raise
        finally:
            probe.remove(_REQUEST, _RESPONSE)
    if (
        not isinstance(reply, dict)
        or reply.get("token") != token
        or reply.get("recordingId") != request["recordingId"]
    ):
        raise Failure("WATCH_NO_RECEIPT", "Mismatched Animation Watch receipt.", 3, written="unknown")
    if reply.get("state") == "error":
        code = reply.get("error")
        if type(code) is not str or not re.fullmatch(r"WATCH_[A-Z_]{1,48}", code):
            code = "WATCH_UNAVAILABLE"
        raise Failure(code, "Debug probe rejected this watch request. Check its targets and status.", 3)
    require(reply.get("state") in ("recording", "finished"), "watch state")
    require(type(reply.get("samples")) is int and 0 <= reply["samples"] <= 2000, "watch samples")
    return {k: reply[k] for k in ("recordingId", "state", "samples")}


def _collect(probe, store, active, wait=False):
    try:
        return _transfer(probe, store, active, wait)
    except Failure as error:
        # An atomically published but invalid terminal record can never improve.
        # Retain it in the app for diagnosis, without wedging every future start.
        if error.code in ("MOTION_RECORDING_INVALID", "INVALID_JSON", "WATCH_FILE_INVALID"):
            (store.folder / ".active").unlink(missing_ok=True)
        raise


def _transfer(probe, store, active, wait):
    key = active["recordingId"]
    name = f"simharbor-watch-{key}.json"
    end = time.monotonic() + (3 if wait else 0)
    while not probe.exists(name, animation.LIMIT):
        if time.monotonic() >= end:
            if not wait:
                return False
            raise Failure("WATCH_PENDING", "Recording ended. Retry stop to collect the file.", 3, recordingId=key)
        time.sleep(0.08)
    with tempfile.TemporaryDirectory(dir=store.folder) as td:
        out = Path(td) / "recording"
        probe.receive(name, out)
        store.save(out.read_bytes(), key, active["targets"], active.get("region"))
    probe.remove(name)
    return True


def _run(probe, store, op, params):
    current = store.folder / ".active"
    active = _read(current)
    if active is not None:
        require(
            type(active) is dict and {"recordingId", "state", "processInstance", "targets"} <= active.keys(),
            "active watch",
        )
        require(
            type(active.get("recordingId")) is str and SESSION_ID.fullmatch(active["recordingId"]), "watch id"
        )
    known = store.ids()
    key = params.get("recordingId") or (active or {}).get("recordingId") or next(iter(known), None)
    if op in ("status", "stop") and key in known:
        if op == "status":
            rec = store.load(key)
            return {
                **store.meta,
                "recordingId": key,
                "state": "finished",
                "samples": rec.samples,
                "retained": True,
            }
        return {**store.query("report", {"recordingId": key}), "state": "finished"}
    if op != "start" and (not active or active["recordingId"] != key):
        raise Failure("WATCH_NOT_FOUND", "No matching active or retained recording.", 3)
    if op == "status":
        done = probe.exists(f"simharbor-watch-{key}.json", animation.LIMIT)
        state = "finished" if done else active["state"]
        if not done and probe.status().get("processInstance") != active["processInstance"]:
            state = "interrupted"
        return {**store.meta, "recordingId": key, "state": state, "retained": False}
    collecting = op == "stop" and active["state"] == "finished"
    if active and active["recordingId"] not in known and _collect(probe, store, active, wait=collecting):
        current.unlink(missing_ok=True)
        if op == "animate":
            raise Failure("WATCH_NOT_FOUND", "Start a new recording before animating.", 3)
        if op == "stop":
            return {**store.query("report", {"recordingId": key}), "state": "finished"}
        active = None
    info = probe.status()
    process = info.get("processInstance")
    if not info.get("connected") or not process:
        raise Failure(
            "ANDROID_STREAM_UNAVAILABLE" if store.platform == "android" else "WATCH_UNAVAILABLE",
            "Connect the Debug app before recording.",
            3,
        )
    if op == "start":
        if active and active["recordingId"] not in known and active["processInstance"] == process:
            raise Failure(
                "WATCH_ACTIVE",
                "Stop or collect the previous recording first.",
                3,
                recordingId=active["recordingId"],
            )
        key = secrets.token_hex(16)
        active = {"recordingId": key, "processInstance": process, "state": "pending", **params}
        write_json(current, active)
    elif active["processInstance"] != process:
        raise Failure("WATCH_INTERRUPTED", "The recording belongs to a different app process.", 3)
    try:
        reply = _control(probe, store.folder, {**params, "operation": op, "recordingId": key})
    except Failure as error:
        if op == "start" and error.details.get("written") != "unknown":
            current.unlink(missing_ok=True)
        if error.code in ("WATCH_NOT_FOUND", "WATCH_IO") or (op == "stop" and error.code == "WATCH_UNAVAILABLE"):
            current.unlink(missing_ok=True)
        error.details["recordingId"] = key
        raise
    if op in ("start", "animate"):
        write_json(current, {**active, "state": reply["state"]})
        return {**store.meta, **reply}
    if reply["state"] != "finished":
        raise Failure("WATCH_PENDING", "The recording has not finished.", 3, recordingId=key)
    # The SDK has accepted stop. Publishing the file can lag behind that
    # receipt. A retry must only collect it, even across a host restart.
    write_json(current, {**active, "state": "finished"})
    _collect(probe, store, active, wait=True)
    current.unlink(missing_ok=True)
    return {**store.query("report", {"recordingId": key}), "state": "finished"}


def execute(probe, store, op, params):
    options = dict(params)
    request_id = options.pop("requestId", None)
    checked = animation.arguments(op, options)
    if op in animation.READS:
        return store.query(op, checked)
    if request_id is None:
        return _run(probe, store, op, checked)
    # A separate public receipt covers staging, SDK exchange and durable collection together.
    require(type(request_id) is str and SESSION_ID.fullmatch(request_id), "requestId")
    folder = private_directory(store.folder / "receipts", create=True)
    path = folder / request_id
    fingerprint = digest([op, checked])
    receipt = _read(path)
    if receipt is not None:
        if receipt["digest"] != fingerprint:
            raise Failure("REQUEST_CONFLICT", "This watch requestId belongs to different inputs.")
        if "error" in receipt:
            error = receipt["error"]
            if op == "stop" and error["code"] == "WATCH_PENDING":
                key = error.get("recordingId")
                # Bind a stop with an omitted ID to the original recording.
                # A later active watch must never receive that input.
                if isinstance(key, str) and SESSION_ID.fullmatch(key):
                    current = store.folder / ".active"
                    active = _read(current)
                    if key not in store.ids() and active and active["recordingId"] == key:
                        if _collect(probe, store, active):
                            current.unlink(missing_ok=True)
                    if key in store.ids():
                        report = store.query("report", {"recordingId": key})
                        result = {**report, "state": "finished", "requestId": request_id}
                        write_json(path, {"digest": fingerprint, "result": result})
                        return result
            raise Failure(error.pop("code"), error.pop("message"), receipt["exit"], **error)
        if "result" not in receipt:
            raise Failure("OUTCOME_UNKNOWN", "Inspect watch.status before retrying.", 4, written="unknown")
        return receipt["result"]
    write_json(path, {"digest": fingerprint})
    try:
        result = {**_run(probe, store, op, checked), "requestId": request_id}
    except Failure as error:
        write_json(path, {"digest": fingerprint, "error": error.public(), "exit": error.exit_code})
        raise
    write_json(path, {"digest": fingerprint, "result": result})
    return result
