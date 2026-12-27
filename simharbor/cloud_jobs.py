"""Portable contracts shared by the scheduler and the trusted worker adapters."""

import hashlib
import re

from .common import encode, parse_json
from .errors import require
from .workspace_store import FILE_LIMIT, relative

KINDS = ("inspect", "exec", "ios", "android", "cutleaf")
PROOFS = ("ios.png", "android.png", "ios.mp4", "android.mp4", "touchrig.json", "acceptance.json")
TERMINAL = ("completed", "verified", "failed", "blocked", "cancelled")
DIGEST = re.compile(r"[a-f0-9]{64}")


def _keys(spec, allowed):
    require(not set(spec).difference({"kind"}, allowed), "supported job fields")


def _flag(spec, name, default=False):
    value = spec.get(name, default)
    require(type(value) is bool, name)
    return value


def _steps(steps):
    """The portable subset of the two platform flow providers."""
    require(type(steps) is list and 1 <= len(steps) <= 32, "one through 32 UI steps")
    for step in steps:
        require(type(step) is dict and set(step) == {"op", "args"}, "UI step")
        op, args = step["op"], step["args"]
        require(op in ("ui.tap", "ui.check", "ui.wait") and type(args) is dict, "supported UI operation")
        selectors = set(args) & {"target", "label"}
        allowed = selectors | ({"timeoutMs"} if op == "ui.wait" else set())
        require(selectors and set(args) <= allowed and (op == "ui.wait" or len(selectors) == 1), "UI selector")
        for key in selectors:
            value = args[key]
            require(type(value) is str and 0 < len(value) <= 256 and "\0" not in value, "literal UI selector")
        timeout = args.get("timeoutMs", 5000)
        require(type(timeout) is int and 100 <= timeout <= 30000, "UI timeout")
    require(steps[-1]["op"] in ("ui.wait", "ui.check"), "final UI assertion")
    return steps


def validate(spec):
    require(isinstance(spec, dict) and spec.get("kind") in KINDS, "job kind")
    require(len(encode(spec).encode()) <= 128 << 10, "job spec up to 128 KiB")
    kind = spec["kind"]
    if kind == "inspect":
        _keys(spec, {"checks"})
        checks = spec.get("checks", [])
        require(isinstance(checks, list) and len(checks) <= 64, "up to 64 inspection rules")
        for rule in checks:
            require(isinstance(rule, dict) and "path" in rule and len(rule) <= 2, "single file rule")
            relative(rule["path"])
            for key, value in rule.items():
                if key == "path":
                    continue
                require(isinstance(value, str) and 0 < len(value.encode()) <= 4096, "inspection value")
                if key == "sha256":
                    require(DIGEST.fullmatch(value), "lowercase SHA-256")
                else:
                    require(key in ("contains", "excludes"), "file check")
        return {"kind": kind, "checks": checks}
    if kind == "exec":
        _keys(spec, {"argv", "outputs", "size", "timeout"})
        args, outputs = spec.get("argv"), spec.get("outputs", [])
        require(
            isinstance(args, list)
            and 1 <= len(args) <= 256
            and all(isinstance(v, str) and "\x00" not in v for v in args)
            and args[0],
            "nonempty command and up to 255 arguments",
        )
        require(isinstance(outputs, list) and len(outputs) <= 64, "up to 64 outputs")
        for path in outputs:
            relative(path)
        require(len(set(outputs)) == len(outputs), "distinct output paths")
        size, timeout = spec.get("size", "small"), spec.get("timeout", 120)
        require(size in ("small", "medium"), "worker size")
        require(type(timeout) is int and 1 <= timeout <= 1800, "timeout in seconds")
        return {"kind": kind, "argv": args, "outputs": outputs, "size": size, "timeout": timeout}
    profile = spec.get("profile", None if kind == "android" else "xcode")
    if kind == "cutleaf":
        _keys(spec, {"profile", "transfer"})
        require(profile in ("xcode", "bazel"), "iOS builder")
        return {"kind": kind, "profile": profile, "transfer": _flag(spec, "transfer")}
    _keys(spec, {"subdir", "package", "profile", "test", "touchrig", "offline", "steps"})
    subdir, package = spec.get("subdir", ""), spec.get("package")
    if subdir != "":
        relative(subdir)
    offline = _flag(spec, "offline")
    if kind == "android":
        require(
            profile is None
            and isinstance(package, str)
            and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*(?:\.[a-zA-Z][a-zA-Z0-9_]*)+", package),
            "Android application ID without Xcode profile",
        )
    else:
        require(
            package is None and not offline and profile in ("xcode", "bazel"), "iOS profile without Android flags"
        )
    return {
        "kind": kind,
        "subdir": subdir,
        "package": package,
        "profile": profile,
        "offline": offline,
        "test": _flag(spec, "test"),
        "touchrig": _flag(spec, "touchrig"),
        **({"steps": _steps(spec["steps"])} if "steps" in spec else {}),
    }


def _inspection(spec, report, body):
    require(len(body) <= 128 << 10, "bounded inspection receipt")
    receipt = parse_json(body)
    require(type(receipt) is dict and type(receipt.get("results")) is list, "inspection rows")
    rows = receipt["results"]
    require(len(rows) == len(spec["checks"]), "one result per inspection")
    for index, (rule, row) in enumerate(zip(spec["checks"], rows)):
        key = next((k for k in rule if k != "path"), "exists")
        require(
            type(row) is dict
            and type(row.get("passed")) is bool
            and row == {"path": rule["path"], "index": index, "check": key, "passed": row["passed"]},
            "matching file inspection",
        )
    matched = sum(row["passed"] for row in rows)
    expected = {
        "phase": "completed" if matched == len(rows) else "failed",
        "checks": len(rows),
        "matched": matched,
    }
    require(
        receipt == {**expected, "results": rows}
        and {k: v for k, v in report.items() if k != "elapsedMs"} == expected,
        "consistent inspection verdict",
    )


def _paired(spec, report, artifacts, job):
    require(set(artifacts) == set(PROOFS), "complete Cutleaf evidence")
    require(report.get("profile") == spec["profile"], "matching build profile")
    platforms = report.get("platforms")
    require(type(platforms) is dict and set(platforms) == {"ios", "android"}, "both platforms")
    stream = parse_json(artifacts["touchrig.json"])
    require(type(stream) is dict and set(stream) == set(platforms), "both TouchRig streams")
    for name, item in platforms.items():
        require(
            isinstance(item, dict) and item.get("phase") == "verified" and item.get("passed") is True,
            "verified exports",
        )
        video = artifacts[name + ".mp4"]
        require(
            video
            and item.get("sha256") == hashlib.sha256(video).hexdigest()
            and artifacts[name + ".png"].startswith(b"\x89PNG\r\n\x1a\n")
            and item.get("download") == {"verified": True, "bytes": len(video)},
            "matching downloaded media",
        )
        checks = item.get("checks")
        touchrig = item.get("touchrig")
        require(
            type(item.get("assertions")) is int
            and item["assertions"] > 0
            and type(checks) is dict
            and checks
            and all(v is True for v in checks.values())
            and type(touchrig) is dict
            and touchrig.get("fresh") is True
            and touchrig.get("matchesEdit") is True
            and touchrig.get("inspection")
            == dict.fromkeys(("process", "screen", "storage", "database", "network", "push"), True)
            and type(stream[name]) is dict
            and type(stream[name].get("seq")) is int
            and touchrig.get("seq") == stream[name]["seq"],
            "complete UI, media and TouchRig evidence",
        )
        if spec["transfer"] and report["phase"] == "verified":
            destination = "android" if name == "ios" else "ios"
            require(
                item.get("transfer") == {"destination": destination, "replayVerified": True},
                "confirmed import and replay on both devices",
            )
    if job is not None:
        receipt = parse_json(artifacts["acceptance.json"])
        expected = {k: v for k, v in report.items() if k != "elapsedMs"}
        expected.update(
            workspace=job["name"], jobId=job["jobId"], revision=job["revision"], attempt=job["attempt"]
        )
        require(receipt == expected, "matching accepted inputs, outputs and attempt")


def _native_tests(kind, counts):
    fields = (
        ("passedTests", "failedTests", "skippedTests", "totalTestCount")
        if kind == "ios"
        else ("tests", "failures", "errors", "skipped")
    )
    require(
        type(counts) is dict and all(type(counts.get(k)) is int and counts[k] >= 0 for k in fields),
        "native test counts",
    )
    if kind == "ios":
        require(
            0 < counts["passedTests"] <= counts["totalTestCount"] and not counts["failedTests"],
            "passing XCTest suite",
        )
    else:
        require(
            counts["tests"] > counts["skipped"] and not counts["failures"] and not counts["errors"],
            "passing Android unit tests",
        )


def _native_state(summary, data):
    observed = parse_json(data)
    require(
        type(observed) is dict
        and set(observed) == {"route", "storage"}
        and type(observed["storage"]) is dict
        and type(summary) is dict
        and summary.get("fresh") is True
        and type(summary.get("seq")) is int
        and summary.get("fields") == sorted(observed["storage"]),
        "matching fresh TouchRig state",
    )


def validate_result(spec, report, artifacts, *, job=None):
    """Check evidence shape before publishing in the lease transaction."""
    require(type(report) is dict and type(artifacts) is dict, "worker report and outputs")
    phase, kind = report.get("phase"), spec["kind"]
    require(phase in ("completed", "verified", "blocked", "failed"), "terminal worker result")
    require(len(encode(report).encode()) <= 256 << 10, "report up to 256 KiB")
    require(len(artifacts) <= 64 and all(isinstance(v, bytes) for v in artifacts.values()), "binary outputs")
    require(sum(map(len, artifacts.values())) <= FILE_LIMIT, "total outputs up to 32 MiB")
    for key in artifacts:
        relative(key)
    if phase == "blocked":
        require(isinstance(report.get("error"), str) and report["error"], "blocked job with a reason")
        if not artifacts:
            return
        require(kind == "cutleaf" and spec["transfer"], "only completed exports before a blocked transfer")
    require(phase != "verified" or kind == "cutleaf", "verified verdict only for the host acceptance suite")
    if phase in ("completed", "verified"):
        require(not report.get("error"), "successful result without an error")
    if kind == "exec":
        require(set(artifacts) == (set(spec["outputs"]) if phase == "completed" else set()), "declared outputs")
        if phase == "completed":
            require(
                type(report.get("exitCode")) is int and report["exitCode"] == 0,
                "successful process",
            )
    elif kind == "inspect":
        require(set(artifacts) == {"report.json"}, "inspection receipt")
        _inspection(spec, report, artifacts["report.json"])
    elif kind == "cutleaf":
        require(set(artifacts) <= set(PROOFS) and phase != "completed", "Cutleaf evidence")
        if phase in ("verified", "blocked"):
            _paired(spec, report, artifacts, job)
    else:
        keys = {"screen.png", "touchrig.json"} if spec["touchrig"] else {"screen.png"}
        require(set(artifacts) <= keys, "native evidence")
        if phase == "completed":
            require(
                set(artifacts) == keys and report.get("launched") is True and report.get("released") is True,
                "launched and released native device",
            )
            require(artifacts["screen.png"].startswith(b"\x89PNG\r\n\x1a\n"), "native screenshot")
            if spec["test"]:
                _native_tests(kind, report.get("tests"))
            if spec["touchrig"]:
                _native_state(report.get("touchrig"), artifacts["touchrig.json"])
            if "steps" in spec:
                require(
                    report.get("flow")
                    == {
                        "steps": len(spec["steps"]),
                        "assertions": sum(step["op"] in ("ui.wait", "ui.check") for step in spec["steps"]),
                    },
                    "executed UI assertions",
                )
