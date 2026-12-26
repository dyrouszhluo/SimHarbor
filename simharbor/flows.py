"""A deterministic tester: no modifications, arbitrary commands, custom predicates or model-provided verdicts."""

import contextlib
import time
import uuid

from . import devices, interactions, runtime
from .common import mkdir, now, write_json
from .contract import OPS, validate
from .errors import Failure, require
from .notifications import encoded_payload
from .touchrig.reports import redact

ASSERTIONS = {"ui.wait", "runtime.wait", "ui.check"}
FLOW_ACTIONS = {key for key in OPS if key.startswith(("ui.", "runtime.", "device."))} | {
    "app.launch",
    "app.terminate",
    "app.url",
    "app.push",
    "gatt",
    "screenshot",
}


def validate_steps(steps, *, acceptance=False):
    validate({"steps": steps}, OPS["flow"].inputs)
    for item in steps:
        require(
            set(item) <= {"op", "args"} and type(item.get("op")) is str and item["op"] in FLOW_ACTIONS,
            "scenario step",
        )
        name = item["op"]
        args = item.get("args", {})
        validate(args, OPS[name].inputs)
        if name == "app.push":
            encoded_payload(args["payload"])
        if name == "ui.wait":
            require(args.get("target") or args.get("label"), "selector")
        if name == "runtime.wait":
            require(args.get("where"), "state assertion")
        if name in ("ui.tap", "ui.type", "ui.check", "ui.press", "ui.scrollTo"):
            require(("target" in args) != ("label" in args), "exactly one selector")
    if acceptance:
        require(steps[-1]["op"] in ASSERTIONS, "end the scenario with an assertion")


def capture(state, folder, *, failure):
    artifacts = {}
    with contextlib.suppress(Failure, OSError):
        artifacts["screenshot"] = interactions.screenshot(state, folder / "screen.png")["path"]
    if failure:
        with contextlib.suppress(Failure, OSError):
            log = runtime.logs(state, lines=40)
            write_json(folder / "app-log.json", log)
            artifacts["log"] = str(folder / "app-log.json")
        with contextlib.suppress(Failure, OSError):
            status = runtime.process_status(state)
            write_json(folder / "process.json", status)
            artifacts["process"] = str(folder / "process.json")
    return artifacts


def run_flow(state, steps, *, folder=None):
    from .session import dispatch

    validate_steps(steps)
    folder = mkdir(folder or devices.path_for(state["name"]) / "flows" / uuid.uuid4().hex)
    start = time.monotonic()
    report = {
        "created": now(),
        "instance": state["id"],
        "device": state["device"],
        "ios": state["runtime"],
        "buildId": (state.get("installed") or {}).get("buildId"),
        "steps": [],
        "assertions": 0,
        "report": str(folder / "report.json"),
    }
    error = None
    for index, step in enumerate(steps):
        op = step["op"]
        args = step.get("args", {})
        began = time.monotonic()
        record = {"index": index, "op": op, "status": "passed"}
        try:
            result = dispatch(state, op, args)
            if op in ASSERTIONS:
                report["assertions"] += 1
                record["observation"] = redact(result)
            if op == "device.privacy":
                record["observation"] = result
            if "observe" in args:
                for field in ("observation", "observationError"):
                    if field in result:
                        record[field] = redact(result[field])
            if op == "screenshot":
                record["path"] = result["path"]
            if op == "ui.tree":
                record["nodes"] = result["total"]
        except Failure as exc:
            error = exc
            record["status"] = "failed" if exc.exit_code == 1 else "blocked"
            record["error"] = redact(exc.public())
            report["failure"] = record
        record["durationMs"] = int((time.monotonic() - began) * 1000)
        report["steps"].append(record)
        if error:
            break
    report["status"] = report["failure"]["status"] if error else "passed"
    report["artifacts"] = capture(state, folder, failure=bool(error))
    report["durationMs"] = int((time.monotonic() - start) * 1000)
    write_json(folder / "report.json", report)
    if error:
        raise Failure(
            error.code, f"Step {index + 1} ({op}) {record['status']}. {error}", error.exit_code, report=report
        ) from None
    return report
