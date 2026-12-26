"""Host-owned acceptance loop shared by any coding model. No model can declare its own success."""

import time
import uuid

from . import assignment as a
from . import devices, flows, learning, runtime
from .common import atomic, mkdir, now, parse_json, write_json
from .errors import Failure, require
from .touchrig.reports import redact
from .workspace import fingerprint, workspace


def short_failure(exc):
    flow = exc.details.get("report", {})
    failed = flow.get("failure", {})
    error = failed.get("error", exc.public())
    output = {"code": exc.code, "message": str(exc)[:600]}
    for key in ("actual", "expected", "diagnostics", "diagnosis", "written", "field", "debug"):
        if key in error:
            output[key] = error[key]
    output = redact(output)
    if failed:
        output.update(
            step=failed["index"] + 1, operation=failed["op"], report=flow["report"], artifacts=flow["artifacts"]
        )
    return output


def next_action(task):
    phase = task["phase"]
    if phase == "verified":
        return "Review evidence and export the patch. The task is complete."
    if phase == "exhausted":
        return "Stop. The attempt budget is spent. Review failures with the host."
    if phase == "verifying":
        return "An attempt is in progress or lost its receipt. If interrupted, run harbor recover on the host."
    if phase == "blocked":
        if task["attempts"][-1].get("failure", {}).get("written") == "unknown":
            return "Inspect the current UI and logs. An earlier action may have been delivered. Do not repeat it."
        return "Inspect the environment and debugger status. Do not guess that the app failed."
    if phase in ("baseline", "edited"):
        return "Call agent.verify to rebuild, launch and check the frozen scenarios."
    failure = task["attempts"][-1]["failure"]
    if failure["code"] == "APP_CRASHED":
        return "Read the crash signal, matched frames and app logs. Set a breakpoint before the fault and verify a focused change."
    if failure["code"] == "BUILD_FAILED":
        return "Read the compiler diagnostics and the affected file. Make a focused patch, then verify."
    if failure.get("written") == "unknown":
        return "Read the app state before taking any further action. Do not repeat the write."
    return "Compare expected and observed state. Inspect the relevant source, patch one cause and verify."


def proofs(attempt):
    """Point to the actual failed round, even after one or more completed scenarios."""
    values = [
        {"scenario": check["scenario"], "round": check["round"], "status": "passed"}
        for check in attempt["checks"]
        if check.get("screenshot")
    ]
    failure = attempt.get("failure", {})
    if attempt.get("scenario") and failure.get("artifacts", {}).get("screenshot"):
        values.append(
            {"scenario": attempt["scenario"], "round": attempt.get("round", 1), "status": attempt["status"]}
        )
    return [{**v, "image": f"/v1/proof/{attempt['sequence']}/{v['round']}-{v['scenario']}"} for v in values]


def evidence(state, task, args):
    sequence, name, repeat = args["sequence"], args["scenario"], args["round"]
    require(
        sequence <= len(task["attempts"]) and name in {s["name"] for s in task["spec"]["scenarios"]},
        "completed scenario",
    )
    path = a.directory(state) / str(sequence) / f"{repeat}-{name}" / "report.json"
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 2 << 20:
        raise Failure("EVIDENCE_UNAVAILABLE", "No completed report for this scenario and round.", 3)
    report = parse_json(path.read_bytes())
    require(report["instance"] == state["id"], "report owner")
    out = {
        k: report[k]
        for k in ("created", "device", "ios", "buildId", "status", "durationMs", "steps", "assertions")
    }
    out.update(args, taskId=task["id"])
    if report.get("artifacts", {}).get("screenshot"):
        out["image"] = f"/v1/proof/{sequence}/{repeat}-{name}"
    return out


def context(state, task):
    attempts = task["attempts"]
    spec = task["spec"]
    summary = {
        "taskId": task["id"],
        "name": spec["name"],
        "goal": spec["goal"],
        "phase": task["phase"],
        "frozenDigest": task["digest"],
        "editable": spec["editable"],
        "attempts": len(attempts),
        "remaining": max(0, spec.get("maxAttempts", 5) - len(attempts)),
        "edits": len(task["edits"]),
        "experiment": task["experiment"],
        "next": next_action(task),
        "lessons": learning.lessons(task),
        "checks": [
            {"name": c["name"], "assertions": [step for step in c["steps"] if step["op"] in flows.ASSERTIONS]}
            for c in spec["scenarios"]
        ],
    }
    for key in ("readOnly", "creatable"):
        if spec.get(key):
            summary[key] = spec[key]
    if task.get("reviews"):
        summary["userReports"] = task["reviews"]
    if attempts:
        summary["last"] = attempts[-1]
        summary["history"] = [
            {
                "sequence": entry["sequence"],
                "status": entry["status"],
                "durationMs": entry["durationMs"],
                "scenario": entry.get("scenario"),
                "proofs": proofs(entry),
                "assertions": sum(check["assertions"] for check in entry["checks"]),
                "failure": {
                    k: value
                    for k, value in entry.get("failure", {}).items()
                    if k in ("step", "code", "operation", "expected", "actual")
                },
            }
            for entry in attempts
        ]
        summary["repeatedFailure"] = (
            len(attempts) >= 2
            and bool(attempts[-1].get("signature"))
            and attempts[-1].get("signature") == attempts[-2].get("signature")
        )
    if summary.get("repeatedFailure") and task["phase"] == "failed":
        summary["next"] = (
            "Same failure twice. Inspect the scenario and its evidence. Check the state before the "
            "failure with a breakpoint or runtime.inspect before changing another file."
        )
    summary["suggestedCalls"] = suggestions(task, summary)
    return summary


def suggestions(task, summary):
    phase = task["phase"]
    last = summary.get("last", {})
    error = last.get("failure", {})
    if phase in ("verified", "exhausted", "verifying"):
        return []
    if phase in ("baseline", "edited"):
        return [{"op": "agent.verify"}]
    calls = []
    if error.get("code") == "APP_CRASHED":
        return [{"op": "app.status", "args": {"waitMs": 3000}}, {"op": "app.logs", "args": {"lines": 40}}]
    if error.get("written") == "unknown" or phase == "blocked":
        return [{"op": "app.status"}, {"op": "debug", "args": {"action": "status"}}]
    if error.get("code") == "BUILD_FAILED":
        calls.append({"op": "build.log", "args": {"lines": 40}})
    if last.get("scenario"):
        calls.append({"op": "agent.scenario", "args": {"name": last["scenario"]}})
    if summary.get("repeatedFailure"):
        calls.append({"op": "debug", "args": {"action": "status"}})
    for hint in summary["lessons"][:2]:
        if hint["path"] in summary["editable"]:
            calls.append({"op": "agent.read", "args": {"path": hint["path"]}})
    return calls or [{"op": "agent.files"}]


def ensure_inputs(state, task):
    root = workspace(state)
    files = task["spec"]["editable"]
    for path in files:
        a.safe_source(root, path)
    new = task["spec"].get("creatable", [])
    for path in new:
        a.safe_source(root, path, allow_new=True)
    if a.fixed_inputs(root, files + new) != task["fixedInputs"]:
        raise Failure("FIXED_INPUTS_CHANGED", "Tests, recipe or non-editable sources changed. Restore them.", 3)
    return fingerprint(root)


def _verify(state, task, result, folder):
    from .session import idle, run_app

    idle(state)
    result["source"] = ensure_inputs(state, task)
    if state["config"]["kind"] == "bazel" and (workspace(state) / "MODULE.bazel").exists():
        # Bazel lockfiles are inputs, so a dependency change must be resolved before assigning the task.
        require((workspace(state) / "MODULE.bazel.lock").is_file(), "build once to generate MODULE.bazel.lock")
    patch = a.diff(state, task)
    result["changedFiles"] = patch["files"]
    if patch["files"]:
        atomic(folder / "changes.patch", patch["patch"].encode())
        result["patch"] = str(folder / "changes.patch")
    product = run_app(state)["build"]
    result["buildId"] = product["id"]
    result["diskHits"] = product.get("cache", {}).get("diskHits", 0)
    if product["source"] != result["source"]:
        raise Failure("SOURCE_CHANGED", "The source changed during the build. The result cannot count.", 3)
    # Verification is deterministic and independent of the model. Start a fresh process for each case.
    for repeat in range(2):
        for index, scenario in enumerate(task["spec"]["scenarios"]):
            result["scenario"] = scenario["name"]
            result["round"] = repeat + 1
            if repeat or index:
                runtime.launch(state)
            report = flows.run_flow(state, scenario["steps"], folder=folder / f"{repeat + 1}-{scenario['name']}")
            result["checks"].append(
                {
                    "scenario": scenario["name"],
                    "round": repeat + 1,
                    "assertions": report["assertions"],
                    "report": report["report"],
                    "screenshot": report["artifacts"].get("screenshot"),
                }
            )
    if ensure_inputs(state, task) != result["source"]:
        raise Failure("SOURCE_CHANGED", "Source changed during verification.", 3)
    # A green first run is useful but is not evidence of a repair.
    baseline = task["attempts"][0] if task["attempts"] else {}
    result["regressionCleared"] = bool(
        baseline.get("status") == "failed"
        and baseline.get("source")
        and baseline["source"] != result["source"]
        and patch["files"]
    )
    result["status"] = "verified"


def verify(state, task):
    if task["phase"] in ("verified", "exhausted", "verifying"):
        raise Failure("TASK_CLOSED", next_action(task), 3)
    attempts = task["attempts"]
    limit = task["spec"].get("maxAttempts", 5)
    require(len(attempts) < limit, "attempt budget")
    index = len(attempts) + 1
    folder = mkdir(a.directory(state) / str(index))
    start = time.monotonic()
    result = {
        "sequence": index,
        "started": now(),
        "status": "blocked",
        "checks": [],
        "hintAvailable": bool(learning.lessons(task)),
        "regressionCleared": False,
        "evidence": str(folder / "attempt.json"),
    }
    task["phase"] = "verifying"
    task["inFlight"] = {"started": result["started"], "id": uuid.uuid4().hex}
    a.persist(state, task)
    try:
        _verify(state, task, result, folder)
    except Failure as exc:
        result["status"] = "failed" if exc.exit_code == 1 else "blocked"
        result["failure"] = short_failure(exc)
        result["signature"] = a.canonical(
            [
                result.get("scenario"),
                exc.code,
                result["failure"].get("step"),
                result["failure"].get("actual"),
                result["failure"].get("expected"),
            ]
        )
    except (OSError, ValueError, KeyboardInterrupt) as exc:
        result["failure"] = {"code": "INTERRUPTED", "message": type(exc).__name__, "written": "unknown"}
        if isinstance(exc, KeyboardInterrupt):
            raise
    finally:
        result["durationMs"] = int((time.monotonic() - start) * 1000)
        _complete(state, task, result)
    return context(state, task)


def _complete(state, task, result):
    attempt = task.pop("inFlight", {})
    if attempt:
        result["attemptId"] = attempt["id"]
    task["attempts"].append(result)
    spent = len(task["attempts"]) >= task["spec"].get("maxAttempts", 5)
    task["phase"] = "exhausted" if spent and result["status"] != "verified" else result["status"]
    folder = mkdir(a.directory(state) / str(result["sequence"]))
    write_json(folder / "attempt.json", {"taskId": task["id"], "specDigest": task["digest"], **result})
    a.persist(state, task)
    learning.record(task, result)


def interrupted(state, task):
    if task["phase"] != "verifying":
        raise Failure("NO_INTERRUPTED_ATTEMPT", "The task has no unfinished verification.", 3)
    sequence = len(task["attempts"]) + 1
    folder = mkdir(a.directory(state) / str(sequence))
    pending = task.get("inFlight", {})
    # Keep partial evidence but refuse to infer success from files left by a terminated worker.
    result = {
        "sequence": sequence,
        "started": pending.get("started", now()),
        "status": "blocked",
        "checks": [],
        "durationMs": 0,
        "durationUnknown": True,
        "regressionCleared": False,
        "evidence": str(folder / "attempt.json"),
        "failure": {
            "code": "INTERRUPTED",
            "message": "No final receipt. Inspect the app before retrying.",
            "written": "unknown",
        },
    }
    _complete(state, task, result)
    return context(state, task)


def invoke(state, name, args, scopes):
    task = a.read_task(state)
    if name == "agent.context":
        return context(state, task)
    if name == "agent.evidence":
        return evidence(state, task, args)
    if name in ("agent.scenario", "agent.reproduce"):
        case = next((c for c in task["spec"]["scenarios"] if c["name"] == args["name"]), None)
        if not case:
            raise Failure("CASE_MISSING", "Use a scenario name from agent.context.", 2)
        if name == "agent.scenario":
            return {"taskId": task["id"], "digest": task["digest"], **case}
        if devices.verify(state) != "Booted":
            raise Failure("NOT_BOOTED", "Boot the simulator before reproducing.", 3)
        through = args.get("through", len(case["steps"]))
        require(through <= len(case["steps"]), "through")
        return {
            "verification": False,
            "scenario": case["name"],
            "report": flows.run_flow(state, case["steps"][:through]),
        }
    if name == "agent.verify":
        if "build" not in scopes:
            raise Failure("UNAVAILABLE", "Task verification needs the build scope.", 3)
        if devices.verify(state) != "Booted":
            raise Failure("NOT_BOOTED", "Boot the simulator before verifying.", 3)
        return verify(state, task)
    if name == "agent.files":
        return {k: task["spec"].get(k, []) for k in ("editable", "creatable", "readOnly")}
    if name == "agent.create":
        return a.create(state, task, **args)
    if name == "agent.read":
        result = a.read(state, task, **args)
        learning.record_read(task, result)
        return result
    if name == "agent.patch":
        return a.patch(state, task, **args)
    if name == "agent.diff":
        result = a.diff(state, task)
        patch = result["patch"]
        revision = a.digest(patch.encode())
        if args.get("revision", revision) != revision:
            raise Failure("STALE_SOURCE", "Changes were made between pages. Read the diff again.", 3)
        offset = args.get("offset", 0)
        require(offset <= len(patch), "offset within patch")
        page = patch[offset : offset + 32000]
        end = offset + len(page)
        cursor = {"offset": end, "revision": revision} if end < len(patch) else None
        return {**result, "patch": page, "truncated": cursor is not None, "revision": revision, "next": cursor}
    raise Failure("UNKNOWN_OPERATION", "Unknown task operation.")
