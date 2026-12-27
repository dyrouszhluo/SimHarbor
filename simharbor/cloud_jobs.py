"""Portable contracts shared by the scheduler and the trusted worker adapters."""

import hashlib
import re
from typing import NamedTuple

from .common import encode, parse_json
from .errors import require
from .workspace_store import FILE_LIMIT, relative

MOBILE = ("ios", "android", "harmony")
STAGES = (
    "device",
    "device_wait",
    "boot_wait",
    "dependencies",
    "build",
    "test",
    "install",
    "launch",
    "debug",
    "flow",
    "speed",
    "timeline",
    "export",
    "media",
    "cleanup",
)
KINDS = ("inspect", "exec", *MOBILE, "cutleaf")
DEBUGGERS = {"ios": "lldb-dap", "android": "jdi-jdwp", "harmony": "ark-cdp"}
DEBUG_ACTIONS = {
    "ios": ("attach", "status", "threads", "stack", "scopes", "variables", "continue", "detach"),
    "harmony": (
        "handshake",
        "attach",
        "entry",
        "script",
        "breakpoint",
        "trigger",
        "hit",
        "location",
        "stack",
        "variables",
        "remove",
        "continue",
        "detach",
    ),
}


class CutleafCrop(NamedTuple):
    ratio: str
    button: str
    width: int
    height: int
    look: str = "Mono"

    @property
    def mono(self):
        return self.look == "Mono"

    @property
    def media_checks(self):
        return MEDIA_CHECKS if self.mono else tuple("color" if k == "monochrome" else k for k in MEDIA_CHECKS)

    def control(self, kind):
        return "landscape" if kind == "ios" and self.button == "wide" else self.button

    @property
    def ratio_milli(self):
        # Swift, Kotlin and ArkTS all round 9/16 * 1000 to 563, ties away from zero.
        return (1000 * self.width + self.height // 2) // self.height


# The suite is part of every immutable job spec and receipt. Preserve the
# original square suite so older jobs still compare with their own rules.
CUTLEAF = "cutleaf-v1"
CROPS = {
    CUTLEAF: CutleafCrop("1:1", "square", 720, 720),
    "cutleaf-feed-v1": CutleafCrop("4:5", "feed", 576, 720),
    "cutleaf-classic-v1": CutleafCrop("4:3", "classic", 960, 720),
    "cutleaf-wide-v1": CutleafCrop("16:9", "wide", 1280, 720),
    "cutleaf-portrait-v1": CutleafCrop("9:16", "portrait", 720, 1280),
}
CROP_SUITES = {crop.ratio: suite for suite, crop in CROPS.items()}
AMBER_SUITES = {ratio: f"cutleaf-amber-{CROPS[suite].button}-v1" for ratio, suite in CROP_SUITES.items()}
for _ratio, _suite_name in AMBER_SUITES.items():
    CROPS[_suite_name] = CROPS[CROP_SUITES[_ratio]]._replace(look="Amber")
LOOKS = {"mono": CROP_SUITES, "amber": AMBER_SUITES}
MEDIA_CHECKS = (
    "h264",
    "visible",
    "duration",
    "ratio",
    "monochrome",
    "motion",
    "aac",
    "audible",
    "sync",
    "composition",
    "motionTiming",
)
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
    """The portable subset shared by all mobile flow providers."""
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
    profile = spec.get("profile", "xcode" if kind in ("ios", "cutleaf") else None)
    if kind == "cutleaf":
        _keys(spec, {"profile", "transfer"})
        require(profile in ("xcode", "bazel"), "iOS builder")
        return {"kind": kind, "profile": profile, "transfer": _flag(spec, "transfer")}
    native = {"subdir", "package", "profile", "test", "touchrig", "offline", "steps", "debug", "suite"}
    extra = {}
    if kind == "harmony":
        for key, default in (("module", "entry"), ("ability", "EntryAbility")):
            value = spec.get(key, default)
            require(type(value) is str and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", value), key)
            extra[key] = value
        extra["installDeps"] = _flag(spec, "installDeps")
    elif kind == "android":
        native.add("module")
        module = spec.get("module", "app")
        # Match android_device.MODULE without shipping the Android adapter in the coordinator.
        require(type(module) is str and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", module), "Android module")
        if module != "app":
            extra["module"] = module
    _keys(spec, native | set(extra))
    subdir, package = spec.get("subdir", ""), spec.get("package")
    if subdir != "":
        relative(subdir)
    offline = _flag(spec, "offline")
    if kind == "harmony":
        require(
            type(package) is str
            and 7 <= len(package) <= 128
            and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*(?:\.[a-zA-Z0-9][a-zA-Z0-9_]*){2,}", package)
            and not any(segment.endswith("_") for segment in package.split("."))
            and profile is None
            and not offline
            and not _flag(spec, "test")
            and not _flag(spec, "touchrig"),
            "HarmonyOS bundle and Stage application options",
        )
    elif kind == "android":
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
    if "suite" in spec:
        require(
            type(spec["suite"]) is str
            and spec["suite"] in CROPS
            and "steps" not in spec
            and subdir == kind
            and (kind == "ios" or package == "dev.simharbor.cutleaf")
            and (kind == "harmony" or _flag(spec, "touchrig"))
            and (kind != "android" or spec.get("module", "app") == "app")
            and (kind != "harmony" or extra["module"] == "entry" and extra["ability"] == "EntryAbility"),
            "frozen Cutleaf suite with default project, app and state provider",
        )
        extra["suite"] = spec["suite"]
    # Preserve byte-for-byte canonical specs for idempotent pre-upgrade requests.
    if _flag(spec, "debug"):
        extra["debug"] = True
    return {
        "kind": kind,
        "subdir": subdir,
        "package": package,
        "profile": profile,
        "offline": offline,
        "test": _flag(spec, "test"),
        "touchrig": _flag(spec, "touchrig"),
        **extra,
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


def check_native_tests(kind, counts):
    """Apply the same test-count requirements to live and archived results."""
    require(kind in ("ios", "android"), "native test platform")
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


def _debug(kind, summary, raw):
    require(0 < len(raw) <= 16 << 10, "bounded debug evidence")
    value = parse_json(raw)
    fields = {"backend", "state", "threads", "frames", "variables", "resumed", "detached"}
    if kind != "ios":
        fields.add("forwardRemoved")
    require(
        type(value) is dict
        and set(value) == fields
        and value["backend"] == DEBUGGERS[kind]
        and value["state"] == "stopped"
        and type(value["threads"]) is int
        and 1 <= value["threads"] <= 65535
        and type(value["frames"]) is list
        and 1 <= len(value["frames"]) <= 24
        and (value["variables"] is None or type(value["variables"]) is int and 0 <= value["variables"] <= 65535)
        and value["resumed"] is True
        and value["detached"] is True
        and value.get("forwardRemoved", True) is True,
        "completed debugger pause, stack, resume and detach",
    )
    for frame in value["frames"]:
        require(
            type(frame) is dict
            and set(frame) <= {"name", "file", "line"}
            and type(frame.get("name")) is str
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]{0,95}", frame["name"])
            and (
                "file" not in frame
                or type(frame["file"]) is str
                and re.fullmatch(
                    r"[A-Za-z_][A-Za-z0-9_-]{0,63}\.(?:swift|mm?|cpp|c|java|kt|ets|ts)", frame["file"]
                )
            )
            and (
                "line" not in frame
                or "file" in frame
                and type(frame["line"]) is int
                and 1 <= frame["line"] <= 10**7
            ),
            "sanitized debugger frames",
        )
    require(_matches(summary, debug_summary(value)) and len(summary) == 4, "consistent debugger receipt")


def _matches(data, expected):
    # Python compares True, 1 and 1.0 as equal. The wire format distinguishes them.
    return type(data) is dict and all(
        k in data and type(data[k]) is type(v) and data[k] == v for k, v in expected.items()
    )


def debug_summary(value):
    return {
        "backend": value["backend"],
        "frames": len(value["frames"]),
        "resumed": value["resumed"],
        "detached": value["detached"],
    }


def check_state(kind, observed, suite=CUTLEAF):
    """Normalize native state only after the independent app observation matches."""
    crop = CROPS[suite]
    square = crop.width == crop.height
    expected = {"durationMs": 3750, "parts": 2, "speedPercent": 200, "mono": crop.mono, "square": square}
    require(type(observed) is dict, "Cutleaf observation")
    if crop.mono:
        # Older app snapshots did not publish every adjustment.
        for field, neutral in (("contrast", 0), ("saturation", 0), ("filter", "Mono")):
            if field in observed:
                require(_matches(observed, {field: neutral}), f"Cutleaf {field}")
    else:
        grade = {"filter": crop.look, "brightness": 10, "contrast": -10, "saturation": 20}
        require(_matches(observed, grade), "Cutleaf Amber adjustments")
        expected.update(grade)
    brightness = expected.get("brightness", 0)
    # Historical square jobs only carry a square flag. For the new suites
    # require the actual editor selection before checking the encoded movie.
    ratio = crop.ratio_milli
    if not square or not crop.mono or "cropRatioMilli" in observed:
        require(_matches(observed, {"cropRatioMilli": ratio}), "observed Cutleaf canvas ratio")
    if not square or not crop.mono:
        expected["cropRatioMilli"] = ratio
    if kind == "harmony":
        require(
            _matches(observed, dict(expected, brightness=brightness, exports=1, previewReady=True))
            and type(observed.get("seq")) is int
            and observed["seq"] > 0
            and type(observed.get("previewPositionMs")) is int
            and 0 < observed["previewPositionMs"] <= 3900,
            "HarmonyOS edit and playback state",
        )
    elif kind == "ios":
        require(
            _matches(
                observed,
                dict(expected, exports=1, brightness=brightness, square=int(square), mono=int(crop.mono)),
            ),
            "iOS TouchRig edit state",
        )
    else:
        require(
            kind == "android"
            and _matches(
                observed,
                {
                    "durationMs": 3750,
                    "clips": 2,
                    "speedPercent": 200,
                    "filter": crop.look,
                    "square": square,
                    "brightness": brightness,
                },
            ),
            "Android TouchRig edit state",
        )
    return expected


def _suite(kind, report, artifacts, suite):
    crop = CROPS[suite]
    result = report.get("acceptance")
    movie = artifacts["Cutleaf.mp4"]
    require(
        type(result) is dict
        and result.get("suite") == suite
        and result.get("checks") == dict.fromkeys(crop.media_checks, True)
        and all(flag is True for flag in result["checks"].values())
        and type(result.get("sourceSha256")) is str
        and DIGEST.fullmatch(result["sourceSha256"])
        and 0 < len(movie) <= 24 << 20
        and result.get("sha256") == hashlib.sha256(movie).hexdigest()
        and type(result.get("speedMs")) is int
        and result["speedMs"] == 4571,
        "Cutleaf export, source, timeline and media checks",
    )
    info = result.get("media")
    require(
        type(info) is dict
        and info.get("video") == "h264"
        and info.get("audio") == "aac"
        and _matches(info, {"width": crop.width, "height": crop.height})
        and all(
            type(info.get(k)) in (int, float) and abs(info[k] - 3.75) <= 0.08
            for k in ("duration", "containerDuration", "audioDuration")
        ),
        f"{crop.width}x{crop.height} H.264/AAC Cutleaf movie within 80 ms",
    )
    flow = report.get("flow")
    require(
        type(flow) is dict
        and type(flow.get("steps")) is int
        and type(flow.get("assertions")) is int
        and 7 <= flow["assertions"] <= flow["steps"] <= 96,
        "Cutleaf UI assertions",
    )
    for key in ("timeline.png", "export.png"):
        require(artifacts[key].startswith(b"\x89PNG\r\n\x1a\n"), "Cutleaf screenshot")
    observed = (
        parse_json(artifacts["state.json"])
        if kind == "harmony"
        else parse_json(artifacts["touchrig.json"])["storage"]
    )
    normalized = check_state(kind, observed, suite)
    require(
        _matches(result.get("state"), normalized) and len(result["state"]) == len(normalized),
        "matching normalized state",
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
    if "locations" in report:
        hints = report["locations"]
        require(
            kind in MOBILE
            and phase in ("blocked", "failed")
            and report.get("stage") in ("build", "test")
            and type(hints) is list
            and 1 <= len(hints) <= 8,
            "bounded compiler locations",
        )
        for item in hints:
            require(
                type(item) is dict
                and set(item) == {"path", "line"}
                and type(item["line"]) is int
                and 1 <= item["line"] <= 9999999,
                "compiler line",
            )
            relative(item["path"])
            require(
                not spec["subdir"] or item["path"].startswith(spec["subdir"] + "/"), "file under native project"
            )
    if phase == "blocked":
        require(isinstance(report.get("error"), str) and report["error"], "blocked job with a reason")
        if kind in MOBILE:
            require("debug" not in report and "acceptance" not in report, "no unverified summaries")
        if not artifacts:
            return
        require(kind == "cutleaf" and spec["transfer"], "only completed exports before a blocked transfer")
    suite = spec.get("suite") in CROPS
    require(
        phase != "verified" or kind == "cutleaf" or suite, "verified verdict only for the host acceptance suite"
    )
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
        require(phase != "failed" or not artifacts, "no unverified native artifacts")
        require(
            ("debug" in report) == (bool(spec.get("debug")) and phase in ("completed", "verified"))
            and ("acceptance" in report) == (suite and phase == "verified"),
            "only requested and verified summaries",
        )
        if spec.get("debug"):
            keys.add("debug.json")
        if suite:
            keys.update(("timeline.png", "export.png", "Cutleaf.mp4"))
            if kind == "harmony":
                keys.add("state.json")
        require(set(artifacts) <= keys, "native evidence")
        if phase in ("completed", "verified"):
            require((phase == "verified") == suite, "correct mobile verdict")
            require(
                set(artifacts) == keys and report.get("launched") is True and report.get("released") is True,
                "launched and released native device",
            )
            require(artifacts["screen.png"].startswith(b"\x89PNG\r\n\x1a\n"), "native screenshot")
            if spec["test"]:
                check_native_tests(kind, report.get("tests"))
            if spec["touchrig"]:
                _native_state(report.get("touchrig"), artifacts["touchrig.json"])
            if kind == "harmony":
                require(
                    report.get("builder") == "hvigor"
                    and type(report.get("hapSha256")) is str
                    and DIGEST.fullmatch(report["hapSha256"])
                    and report.get("bundle") == spec["package"],
                    "installed HarmonyOS build",
                )
            if spec.get("debug"):
                _debug(kind, report.get("debug"), artifacts["debug.json"])
            if suite:
                _suite(kind, report, artifacts, spec["suite"])
            if "steps" in spec:
                require(
                    _matches(
                        report.get("flow"),
                        {
                            "steps": len(spec["steps"]),
                            "assertions": sum(step["op"] in ("ui.wait", "ui.check") for step in spec["steps"]),
                        },
                    )
                    and len(report["flow"]) == 2,
                    "executed UI assertions",
                )
