"""One JSON line per model decision. The model never supplies the test verdict or a host command."""

import contextlib
import os
import select
import subprocess
import sys
import time
import uuid

from . import PROTOCOL, assignment, containers, learning
from .common import encode, now, parse_json, stop_process, write_json
from .contract import OPS
from .errors import Failure, require
from .host import ROOT

MAX_LINE = 128 * 1024
ALLOWED = frozenset(OPS) - {
    "boot",
    "app.install",
    "record",
    "video.start",
    "video.stop",
    "events",
    "build",
    "run",
    "test",
}


def deliver(stream, message, timeout):
    """An unresponsive child must not strand the host on a full stdin pipe."""
    deadline = time.monotonic() + timeout
    data = memoryview((encode(message) + "\n").encode())
    fd = stream.fileno()
    os.set_blocking(fd, False)
    try:
        while data:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([], [stream], [], left)[1]:
                raise Failure("DRIVER_TIMEOUT", "The driver did not read its input.", 4)
            try:
                data = data[os.write(fd, data) :]
            except BlockingIOError:
                continue
    except BrokenPipeError:
        raise Failure("DRIVER_EXITED", "Driver closed stdin before a decision.", 4) from None
    finally:
        os.set_blocking(fd, True)


def decision(stream, timeout):
    deadline = time.monotonic() + timeout
    data = bytearray()
    while len(data) < MAX_LINE:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([stream], [], [], left)[0]:
            raise Failure("DRIVER_TIMEOUT", "No JSON decision within the per-step timeout.", 4)
        chunk = os.read(stream.fileno(), min(8192, MAX_LINE - len(data)))
        if not chunk:
            raise Failure("DRIVER_EXITED", "The driver closed its output before verification.", 4)
        data.extend(chunk)
        if b"\n" in chunk:
            require(data.count(b"\n") == 1 and data.endswith(b"\n"), "one decision per line")
            reply = parse_json(data)
            require(type(reply) is dict, "driver decision")
            if set(reply) == {"stop"}:
                require(type(reply["stop"]) is str and len(reply["stop"]) <= 256, "stop reason")
                return reply
            require(
                set(reply) <= {"op", "args"}
                and type(reply.get("op")) is str
                and reply["op"] in ALLOWED
                and type(reply.get("args", {})) is dict,
                "driver operation",
            )
            return reply
    raise Failure("DRIVER_TOO_LARGE", "Driver decision exceeds 128 KiB.")


def run_loop(session, proc, context, receipt, steps, timeout):
    previous = None
    for step in range(1, steps + 1):
        if context["phase"] in ("verified", "exhausted", "verifying"):
            break
        message = {
            "protocol": PROTOCOL,
            "step": step,
            "remainingSteps": steps - step + 1,
            "context": context,
            "previous": previous,
        }
        if step == 1:
            message["operations"] = sorted(op for op in ALLOWED if OPS[op].scope in session.scopes)
        deliver(proc.stdin, message, timeout)
        reply = decision(proc.stdout, timeout)
        if "stop" in reply:
            receipt["stopped"] = True
            break
        name = reply["op"]
        args = reply.get("args", {})
        record = {"step": step, "op": name, "at": now(), "status": "ok"}
        start = time.monotonic()
        try:
            data = session.call(name, args, f"{receipt['id']}-{step}")
            if name == "agent.read":
                receipt["reads"] += 1
                receipt["readBytes"] += len(data["text"].encode())
                if receipt["reads"] == 1:
                    receipt["hintFirst"] = any(item["path"] == data["path"] for item in context["lessons"])
            if name in ("agent.context", "agent.verify"):
                context = data
                data = {"phase": data["phase"]}
            previous = {"op": name, "data": data}
        except Failure as exc:
            record["status"] = exc.code
            previous = {"op": name, "error": exc.public()}
        record["durationMs"] = round(1000 * (time.monotonic() - start))
        receipt["steps"].append(record)
        if name not in ("agent.verify", "agent.context") and name.startswith("agent."):
            context = session.call("agent.context")
        if context["taskId"] != receipt["taskId"]:
            raise Failure("TASK_CHANGED", "The bound task was replaced. Reconnect to the instance.", 3)
    return context


def validate_options(command, *, example=False, docker=False, image=None, steps=30, timeout=120):
    require(1 <= steps <= 200 and 1 <= timeout <= 1800, "driver budget")
    require(
        (example or bool(image)) != bool(command) and not (example and image),
        "choose --example, --image or -- COMMAND",
    )
    require(not image or docker, "--image requires --docker")
    require(not docker or not command, "use a prebuilt --image with --docker")
    if image:
        containers.validate_image(image)


def loop(session, command, *, example=False, docker=False, image=None, steps=30, timeout=120):
    validate_options(command, example=example, docker=docker, image=image, steps=steps, timeout=timeout)
    from .session import Session

    session = Session(session.name, session.scopes, identity=session.identity, pin_task=True)
    context = session.call("agent.context")
    if context["phase"] in ("verified", "exhausted", "verifying"):
        raise Failure("TASK_CLOSED", context["next"], 3)
    key = uuid.uuid4().hex
    receipt = {
        "id": key,
        "taskId": context["taskId"],
        "started": now(),
        "steps": [],
        "reads": 0,
        "readBytes": 0,
        "hintFirst": False,
        "fixture": example,
        "container": docker,
    }
    output = assignment.directory(session.state()) / ("driver-" + key + ".json")
    container = None
    if docker:
        container, command = containers.command(image=image)
    elif example:
        command = [sys.executable, "-u", str(ROOT / "examples/bookmark_driver.py")]
    try:
        with subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            start_new_session=True,
            env={k: v for k, v in os.environ.items() if k not in ("SIMHARBOR_TOKEN", "SIMHARBOR_URL")},
        ) as proc:
            try:
                context = run_loop(session, proc, context, receipt, steps, timeout)
            finally:
                with contextlib.suppress(OSError):
                    proc.stdin.close()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    stop_process(proc)
    finally:
        containers.cleanup(container)
        receipt["finished"] = now()
        receipt["phase"] = context["phase"]
        if output.parent.is_dir():
            write_json(output, receipt)
        learning.record_driver(receipt)
    return {
        "phase": context["phase"],
        "last": context.get("last", {}),
        "taskId": context["taskId"],
        "steps": len(receipt["steps"]),
        "reads": receipt["reads"],
        "readBytes": receipt["readBytes"],
        "hintFirst": receipt["hintFirst"],
        "trace": str(output),
        "next": context["next"],
    }
