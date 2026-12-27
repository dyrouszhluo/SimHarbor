"""Operator-selected compute on an immutable input revision. Nothing writes back automatically."""

import os
import select
import subprocess
import tempfile
import time

from . import containers, workspace_store
from .common import encode, parse_json, stop_process
from .errors import Failure, require

CLOCK = time.monotonic


def millis(start, end=None):
    return round(((CLOCK() if end is None else end) - start) * 1000)


def pack(stream, branch, revision, argv, outputs, timeout):
    with workspace_store.connect() as db:
        _, tree = branch.view(db, revision)
        info = {
            "argv": argv,
            "outputs": outputs,
            "timeout": timeout,
            "files": [[key, record[1], record[2]] for key, record in tree.items()],
        }
        header = (encode(info) + "\n").encode()
        require(len(header) < 8 << 20, "workspace manifest")
        stream.write(header)
        for entry in tree.values():
            stream.write(workspace_store.get(db, entry))
    stream.seek(0)


def receive(proc, timeout, started, outputs):
    deadline = CLOCK() + timeout + 90

    def chunk(count):
        seconds = deadline - CLOCK()
        if seconds <= 0 or not select.select([proc.stdout], [], [], seconds)[0]:
            raise Failure("COMPUTE_TIMEOUT", "The isolated worker exceeded its deadline.", 3)
        return os.read(proc.stdout.fileno(), count)

    if chunk(1) != b"+":
        raise Failure("COMPUTE_START", "Docker did not materialize the requested revision.", 3)
    ready = CLOCK()
    if chunk(1) != b"=":
        raise Failure("COMPUTE_LOST", "The isolated process did not report an exit.", 3)
    ended = CLOCK()
    data = bytearray()
    while True:
        blob = chunk(128 * 1024)
        if not blob:
            break
        data.extend(blob)
        require(len(data) <= (33 << 20), "bounded output")
    if proc.wait(timeout=5):
        raise Failure("COMPUTE_LOST", "The isolated worker could not finish the transfer.", 3)
    header, sep, body = data.partition(b"\n")
    require(sep and len(header) <= 1 << 20, "workspace response")
    result = parse_json(header)
    require(
        type(result) is dict
        and set(result) <= {"exitCode", "error", "outputs", "log", "truncated"}
        and type(result.get("exitCode")) is int
        and type(result.get("log")) is str
        and type(result.get("outputs")) is dict
        and len(body) <= workspace_store.FILE_LIMIT,
        "workspace result",
    )
    ok = result["exitCode"] == 0 and not result.get("error")
    sizes = result.pop("outputs")
    require(set(sizes) == (set(outputs) if ok else set()), "declared outputs")
    artifacts = {}
    offset = 0
    for key, size in sizes.items():
        require(type(size) is int and 0 <= size <= len(body) - offset, "valid output size")
        artifacts[key] = bytes(body[offset : offset + size])
        offset += size
    require(offset == len(body), "complete output")
    report = {
        **result,
        "phase": "completed" if ok else "failed",
        "attachMs": millis(started, ready),
        "executionMs": millis(ready, ended),
    }
    return report, artifacts, ended


def docker(branch, revision, args, command):
    requested = CLOCK()
    name, cmd = containers.command(workspace_size=args.size)
    try:
        started = CLOCK()
        with tempfile.TemporaryFile() as stream:
            pack(stream, branch, revision, command, args.output, args.timeout)
            with subprocess.Popen(
                cmd, stdin=stream, stdout=subprocess.PIPE, start_new_session=True, bufsize=0
            ) as proc:
                try:
                    report, outputs, ended = receive(proc, args.timeout, started, args.output)
                finally:
                    stop_process(proc)
        report.update(size=args.size, network=False)
        report["imageMs"] = millis(requested, started)
        report["readyMs"] = millis(requested, started) + report["attachMs"]
        return report, outputs, ended
    finally:
        containers.cleanup(name)


def execute(args, command):
    kind = "docker" if args.workspace_action == "exec" else args.platform
    if kind == "docker":
        require(command and len(command) <= 256 and all("\0" not in v for v in command), "command after --")
        require(1 <= args.timeout <= 1800, "timeout from 1 to 1800 seconds")
        require(len(args.output) == len(set(args.output)) <= 64, "up to 64 distinct outputs")
        for path in args.output:
            workspace_store.relative(path)
    else:
        from .workspace_native import validate

        validate(args)
    branch = workspace_store.Workspace(args.name)
    with branch.running(kind, args.at) as (job, revision):
        start = CLOCK()
        if kind == "docker":
            report, outputs, ended = docker(branch, revision, args, command)
        else:
            from .workspace_native import run

            report, outputs, ended = run(branch, revision, args, job)
        report["elapsedMs"] = millis(start)
        branch.finish(job, report, outputs)
    # Include publication and read-back. Never label the run as the current HEAD
    # without checking the branch again, even if nothing else was attached.
    handoff = millis(ended)
    with workspace_store.connect(write=True) as db:
        db.execute("UPDATE runs SET result=? WHERE id=?", (encode({**report, "handoffMs": handoff}), job))
    return branch.result(job)
