"""One trusted acceptance scenario with three native input and evidence providers."""

import hashlib
import tempfile
import time
from pathlib import Path

from . import cloud_debug, cloud_jobs, media_check
from .cloud_compare import MOVIE, SAMPLE, SOURCES
from .common import encode, parse_json
from .errors import Failure, require
from .workspace_native import observe, stage

ARK_FILES = "data/storage/el2/base/haps/entry/files/"


def preflight(root):
    """Compare the actual materialization with the operator's stock clip before building."""
    reference = SAMPLE.read_bytes()
    for name in SOURCES:
        path = root / name
        if not path.is_file() or path.stat().st_size != len(reference) or path.read_bytes() != reference:
            raise Failure("SOURCE_MISMATCH", "The native suite requires the stock Cutleaf sample.", 1)
    if not media_check.available():
        raise Failure("TOOL_MISSING", "The native suite requires FFmpeg and ffprobe.", 3)


def scenario(kind, suite=cloud_jobs.CUTLEAF):
    """Map the same edit to each native set of stable accessibility identifiers."""
    ios = kind == "ios"
    crop = cloud_jobs.CROPS[suite]
    duration = "time.duration" if ios else "player_total"

    def tap(name):
        return {"op": "ui.tap", "args": {"target": name if ios else name.replace(".", "_")}}

    def wait(target, label=None):
        args = {"target": target, "timeoutMs": 30000}
        if label is not None:
            args["label"] = label
        return {"op": "ui.wait", "args": args}

    def storage(**values):
        where = {"storage." + k: v for k, v in values.items()}
        return {"op": "runtime.wait", "args": {"where": where, "timeoutMs": 15000}}

    def adjustment(name, value):
        if ios:
            return storage(**{name: value})
        label = f"+{value}" if kind == "harmony" and value > 0 else str(value)
        return wait(f"adjust_{name}_value", label)

    def tab(name):
        if kind == "android":  # All three rows are always visible.
            return []
        return [tap("adjust." + name + ("" if ios else ".tab"))]

    grade = (
        [tap("edit.undo"), adjustment("brightness", 0)]
        if crop.mono
        else [
            *tab("contrast"),
            tap("adjust.contrast.minus"),
            adjustment("contrast", -10),
            *tab("saturation"),
            tap("adjust.saturation.plus"),
            tap("adjust.saturation.plus"),
            adjustment("saturation", 20),
            tap("edit.undo"),
            adjustment("saturation", 10),
            tap("edit.redo"),
            adjustment("saturation", 20),
        ]
    )
    speed = [wait(duration, "00:08.00"), tap("tool.speed")]
    for rate, clock in (("0.75", "00:10.67"), ("1.25", "00:06.40"), ("1.75", "00:04.57")):
        speed.extend((tap("speed." + (rate if ios else rate.replace(".", "")) + "x"), wait(duration, clock)))
    timeline = [
        tap("speed.1x"),
        wait(duration, "00:08.00"),
        tap("tool.split"),
        storage(parts=2) if ios else wait("clip_1"),
        tap("tool.trim"),
        tap("trim.end.minus"),
        wait(duration, "00:07.50"),
        tap("tool.crop"),
        tap("crop." + crop.control(kind)),
        tap("tool.filter"),
        tap("filter." + crop.look.lower()),
        tap("tool.adjust"),
        tap("adjust.brightness.plus"),
        adjustment("brightness", 10),
        *grade,
        tap("tool.speed"),
        tap("speed.2x"),
        wait(duration, "00:03.75"),
        wait("time.current" if ios else "player_time", "00:02.00"),
    ]
    if kind == "harmony" and not crop.mono:
        # An AVPlayer frame with live filters may be visible while the
        # independent paused-frame renderer processes the last edit.
        timeline.append(wait("player_graded_still"))
    export = [tap("edit.export"), wait("export.done" if ios else "export_done")]
    if ios:
        export.append(storage(exports=1))
    elif kind == "harmony":
        export.append(wait("export_status", "Video ready"))
    return (("speed", speed), ("timeline", timeline), ("export", export))


def _exercise(
    kind, report, files, *, drive, capture, state, pull, fresh, debug_split=None, suite=cloud_jobs.CUTLEAF
):
    flow = {"steps": 0, "assertions": 0}
    speed_ms = None

    def run(steps):
        try:
            result = drive(steps)
        except Failure as exc:
            details = exc.details.get("report", {})
            ran = details.get("steps", [])
            index = (details.get("failure") or {}).get("index", len(ran))
            if type(index) is int and 0 <= index < len(steps):
                exc.details["failedStep"] = flow["steps"] + index + 1
            raise
        require(len(result["steps"]) == len(steps), "all native UI actions ran")
        flow["steps"] += len(result["steps"])
        flow["assertions"] += result["assertions"]

    for phase, steps in scenario(kind, suite):
        with stage(phase):
            if phase == "export" and not fresh():
                raise Failure("STALE_MOVIE", "Expected a clean export destination on a new phone.", 1)
            if phase == "timeline" and debug_split:
                # The debugger owns this single tap. Never retry it or replay it in the flow.
                index = next(
                    i for i, s in enumerate(steps) if s["args"].get("target") in ("tool.split", "tool_split")
                )
                run(steps[:index])
                with stage("debug"):
                    evidence = debug_split()
                    files["debug.json"] = encode(evidence).encode()
                    report["debug"] = cloud_jobs.debug_summary(evidence)
                    flow["steps"] += 1
                steps = steps[index + 1 :]
            run(steps)
            if phase == "speed":
                speed = state(phase)
                speed_ms = speed.get("durationMs")
                if speed_ms != 4571 or speed.get("speedPercent") != 175:
                    raise Failure("STATE_MISMATCH", "The app did not apply 1.75x to the eight-second clip.", 1)
            files["screen.png" if phase == "speed" else phase + ".png"] = capture()
    with stage("export"):
        final = state("export")
        normalized = cloud_jobs.check_state(kind, final, suite)
    with stage("media"), tempfile.TemporaryDirectory(prefix="cutleaf-video-") as temp:
        path = Path(temp) / MOVIE
        pull(path)
        require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 24 << 20, "exported MP4")
        crop = cloud_jobs.CROPS[suite]
        measured = media_check.check(
            path,
            duration=3.75,
            ratio=crop.ratio,
            audio=True,
            mono=crop.mono,
            color=not crop.mono,
            motion=True,
            reference=SAMPLE,
            speed=2,
            tolerance=0.08,
        )
        size = (measured["media"]["width"], measured["media"]["height"])
        expected = (crop.width, crop.height)
        if not measured["passed"] or size != expected:
            raise Failure(
                "MEDIA_MISMATCH",
                "The decoded export does not match the edit.",
                1,
                checks={**measured["checks"], "dimensions": size == expected},
                expectedSize=list(expected),
                actualSize=list(size),
            )
        files[MOVIE] = path.read_bytes()
        report.update(
            phase="verified",
            flow=flow,
            acceptance={
                "suite": suite,
                "sourceSha256": hashlib.sha256(SAMPLE.read_bytes()).hexdigest(),
                "sha256": hashlib.sha256(files[MOVIE]).hexdigest(),
                "state": normalized,
                "speedMs": speed_ms,
                "media": measured["media"],
                "checks": measured["checks"],
            },
        )


def _touchrig(report, files, read, phase, *, changes):
    # The UI and the SDK stream have independent clocks. Poll state without repeating input.
    deadline = time.monotonic() + 15
    while True:
        observe(report, files, read, timeout=max(0, deadline - time.monotonic()), changes=changes)
        storage = parse_json(files["touchrig.json"])["storage"]
        if phase == "speed" and storage.get("speedPercent") == 175:
            return storage
        if phase == "export" and storage.get("durationMs") == 3750 and storage.get("exports", 1) == 1:
            return storage
        if time.monotonic() >= deadline:
            raise Failure("STATE_MISMATCH", "No matching TouchRig observation.", 1)
        time.sleep(0.2)


def ios(session, report, files, *, debug=False, suite=cloud_jobs.CUTLEAF):
    from examples.Cutleaf.tools.acceptance import ios_stamp

    from . import delivery

    def read():
        return session.call("touchrig.stream", {"operation": "snapshot"})

    def changes(cursor):
        return session.call("touchrig.stream", {"operation": "changes", **cursor})

    _exercise(
        "ios",
        report,
        files,
        drive=lambda steps: session.call("flow", {"steps": steps}),
        capture=lambda: Path(session.call("screenshot")["path"]).read_bytes(),
        state=lambda phase: _touchrig(report, files, read, phase, changes=changes),
        pull=lambda path: delivery.pull(session, MOVIE, path),
        fresh=lambda: ios_stamp(session) is None,
        debug_split=(lambda: cloud_debug.ios(session, split=True)) if debug else None,
        suite=suite,
    )


def android_run(device, report, files, *, debug=False, suite=cloud_jobs.CUTLEAF):
    from examples.Cutleaf.tools.acceptance import android_stamp

    from . import android, android_touchrig

    def read():
        return android_touchrig.execute(device, "stream.snapshot", {})

    def changes(cursor):
        return android_touchrig.execute(device, "stream.changes", cursor)

    _exercise(
        "android",
        report,
        files,
        drive=lambda steps: android.run_steps(device, steps),
        capture=lambda: android.screen(device),
        state=lambda phase: _touchrig(report, files, read, phase, changes=changes),
        pull=lambda path: android.artifact(device, path, MOVIE),
        fresh=lambda: not android_stamp(device),
        debug_split=(lambda: cloud_debug.android_split(device)) if debug else None,
        suite=suite,
    )


def harmony(device, report, files, drive, *, debug_split=None, suite=cloud_jobs.CUTLEAF):
    def read():
        raw = device._command("shell", "-b", device.bundle, "cat", ARK_FILES + "cutleaf-state.json")
        require(0 < len(raw) <= 4096, "bounded debug state")
        data = parse_json(raw)
        require(type(data) is dict and type(data.get("seq")) is int, "HarmonyOS app observation")
        return raw, data

    def state(phase):
        _, before = read()
        if phase == "speed":
            return before
        require(before.get("previewReady") is True, "prepared export preview")
        device.interact("ui.tap", {"target": "export_play"})
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            raw, after = read()
            if after["seq"] > before["seq"] and after.get("previewPositionMs", 0) > before.get(
                "previewPositionMs", 0
            ):
                files["state.json"] = raw.encode()
                return after
            time.sleep(0.25)
        raise Failure("PLAYBACK_FAILED", "The exported HarmonyOS preview did not advance.", 1)

    def fresh():
        _, data = read()
        return data.get("exports") == 0 and data.get("screen") == "editor"

    _exercise(
        "harmony",
        report,
        files,
        drive=drive,
        debug_split=debug_split,
        suite=suite,
        capture=lambda: device.screen()[0],
        state=state,
        pull=lambda path: device._command("file", "recv", "-b", device.bundle, ARK_FILES + MOVIE, path),
        fresh=fresh,
    )
