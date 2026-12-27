"""Run a native scroll, learn its timing, replay the table, then measure fresh renders."""

import argparse
import contextlib
import hashlib
import math
import os
import shutil
import sys
from pathlib import Path

from vendor.touchrig.apploop import motion

from . import media_check, motion_compare, motion_fit, motion_native
from .common import atomic, encode, write_json
from .errors import Failure
from .motion_example import Example


def experiment(device, out, limits, repeats, attempts, *, reference=None):
    """Retry only inconclusive captures. Never replace a failed comparison with a better trial."""
    runs = []
    saved = reference is not None
    summary = {
        "format": "simharbor-system-motion/v1",
        "source": "paired-from" if saved else "example" if isinstance(device, Example) else "live",
        "platform": reference["platform"] if saved else device.platform,
        "node": reference["node"] if saved else device.node,
        "channel": "y",
        "limits": limits,
        "repeats": repeats,
        "attemptsPerCapture": attempts,
        "runs": runs,
    }

    def record(label, scene, source=None, settle=1.4):
        for attempt in range(1, (1 if saved else attempts) + 1):
            name = f"{label}-{attempt}"
            print(f"{summary['platform']} {name} {scene}", file=sys.stderr, flush=True)
            if saved:
                trace = reference
            elif isinstance(device, Example):
                trace = device.trace(label)
            else:
                rec = device.capture(scene, settle)
                try:
                    raw = motion_compare.trace(rec, device.platform, device.node)
                except motion.MotionError as exc:
                    raise Failure("WATCH_QUERY_INVALID", str(exc), 3) from None
                trace = motion_compare.validate_trace(raw, device.platform)
            require_unique(trace, runs)
            write_json(out / (name + ".json"), trace)
            original, candidate = (trace, None) if source is None else (source, trace)
            result, table = motion_fit.evaluate(original, candidate, "y", limits)
            folder = out / name
            motion_fit.save(folder, result, table)
            verdict = result["outcome"]
            run = {
                "name": name,
                "scene": scene,
                "recordingId": trace["recordingId"],
                "outcome": verdict,
                "reasons": result["reasons"],
                "errors": result.get("errors"),
            }
            runs.append(run)
            print(f"{name} {verdict} {' '.join(run['reasons'])}", file=sys.stderr, flush=True)
            write_json(out / "run.json", {**summary, "outcome": "incomplete"})
            if verdict != "inconclusive":
                break
        return trace, result, folder

    trace, fit, folder = record("reference", "saved-scroll" if saved else "system-scroll")
    if saved:
        summary["fitOutcome"] = fit["outcome"]
    if fit["outcome"] != "passed":
        return {**summary, "outcome": fit["outcome"], "reasons": ["reference"]}
    table = folder / "playback.json"
    summary.update(
        reference=folder.name,
        model=fit["model"],
        features=fit["features"],
        playbackSha256=hashlib.sha256(table.read_bytes()).hexdigest(),
    )
    # Freeze the model before observing any second system run or rendering.
    if saved:
        # Motion Lab always moves 160 logical units upward. A saved fit
        # supplies timing alone and can never certify any newly rendered frame.
        if abs(fit["reference"]["delta"] + 160) > 1:
            return {**summary, "outcome": "inconclusive", "reasons": ["reference-travel"]}
        return {**summary, "outcome": "incomplete", "reasons": []}
    if isinstance(device, Example):
        if not device.matches(summary["playbackSha256"]):
            return {**summary, "outcome": "inconclusive", "reasons": ["playback-changed"]}
    else:
        device.put(table)
    _, baseline, _ = record("system-repeat", "system-scroll", trace)
    _, control, _ = record("linear", "linear-scroll", trace)
    results = []
    for n in range(1, repeats + 1):
        _, observed, _ = record(
            f"replay-{n}", "fitted-scroll", trace, 0.7 + fit["reference"]["durationMs"] / 1000
        )
        results.append(observed["outcome"])
    reasons = []
    if baseline["outcome"] != "passed":
        reasons.append("system-variability")
    # The negative must exercise the shape gate. A slow or short run alone is
    # insufficient proof that the harness distinguishes timing functions.
    if control["outcome"] != "failed" or "curve" not in control["reasons"]:
        reasons.append("linear-control")
    if any(v != "passed" for v in results):
        reasons.append("reproduction")
    # A reproduced mismatch stays visible even if another observation is invalid.
    outcome = "failed" if "failed" in results else "inconclusive" if reasons else "passed"
    return {**summary, "outcome": outcome, "reasons": reasons}


def require_unique(trace, runs):
    if any(row["recordingId"] == trace["recordingId"] for row in runs):
        raise Failure("REUSED_CAPTURE", "Expected a different recording for each trial.", 3)


def publish(out, result):
    """Only relative paths and measurement data are used by the offline report."""
    template = Path(__file__).with_name("web").joinpath("system-motion.html").read_text(encoding="utf-8")
    payload = encode(result).replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    write_json(out / "run.json", result)
    atomic(out / "index.html", template.replace("__RUN_JSON__", payload).encode())


def screen_pair(device, out, result, *, window_video=False, paired=False, max_px=None):
    """Additional video passes are independent of the original timing trials."""
    if result.get("source") != "paired-from":
        result.setdefault("traceOutcome", result["outcome"])
    key = "paired" if paired else "screen"
    try:
        if window_video and not device.window_binary:
            device.enable_window_video()
        result["screenMethod"] = getattr(device, "screen_method", None)
        duration = result["features"]["durationMs"]
        if paired:
            if isinstance(device, Example):
                check = device.paired(out, max_px)
            else:
                trials = result["pairedAttempts"] = []
                check = _paired_series(
                    device, out, duration, trials, result["attemptsPerCapture"], result["repeats"], max_px
                )
            result["paired"] = check
            outcome = check["outcome"]
        else:
            screens = _record_screens(device, out, duration)
            result["screens"] = screens
            outcome = screens["comparison"]["outcome"]
    except (Failure, OSError, motion.MotionError) as exc:
        # Screen evidence is independent and optional. Keep the completed timing
        # trials, never retry an input or imply that missing video was verified.
        code = (
            exc.code
            if isinstance(exc, Failure)
            else ("IO_ERROR" if isinstance(exc, OSError) else "WATCH_QUERY_INVALID")
        )
        result[key + "Failure"] = {"code": code}
        print(f"screen evidence unavailable ({code}): {exc}", file=sys.stderr, flush=True)
        failed = any(t["outcome"] == "failed" for t in result.get("pairedAttempts", []))
        outcome = "failed" if paired and failed else "inconclusive"
    if result.get("source") == "paired-from":
        result["outcome"] = outcome
    if outcome != "passed":
        result["reasons"].append(key)
        if result["outcome"] != "failed":
            result["outcome"] = outcome


def _paired_series(device, out, duration, trials, attempts, repeats, max_px=None):
    # Report the worst complete round. A later good movie cannot hide a
    # mismatch, nor can missing coverage confer a passing verdict.
    rounds = [_paired_capture(device, out, duration, trials, attempts, i + 1, max_px) for i in range(repeats)]
    priority = {"failed": 2, "inconclusive": 1, "passed": 0}
    worst = max(rounds, key=lambda r: (priority[r["outcome"]], r.get("peakPx", 0)))
    if not worst.get("captureError"):
        shutil.copyfile(out / (worst["name"] + ".mp4"), out / "screen-paired.mp4")
    return worst


def _paired_capture(device, out, duration, trials, attempts, index, max_px=None):
    from . import motion_paired

    for n in range(1, attempts + 1):
        name = f"screen-paired-{index}-{n}"
        print(f"{device.platform} {name}", file=sys.stderr, flush=True)
        video = out / (name + ".mp4")
        try:
            rec = device.capture("paired-scroll", 1.4 + duration / 1000, screen=video)
        except Failure as exc:
            # The debug app acknowledged and stopped this trial, but explicitly
            # discarded the pixels. Do not replay an uncertain command.
            if exc.code != "COMPONENT_REJECTED":
                raise
            recording = exc.details["recordingId"]
            check = {
                "captureError": exc.code,
                "outcome": "inconclusive",
                "points": [],
                "method": device.screen_method,
                "reasons": ["component-" + exc.details["reason"]],
            }
        else:
            recording = rec.recording_id
            # Measure only the actual movie. The probe supplies the trial ID.
            check = motion_paired.inspect(video, device.platform, device.screen_method, max_px)
            if device.platform == "harmony" and device.component_timing:
                from . import harmony_component

                harmony_component.assess(check, device.component_timing)
        row = {"name": name, "recordingId": recording, **check}
        require_unique(row, trials)
        write_json(out / (name + ".json"), row)
        trials.append(row)
        print(name, check["outcome"], *check["reasons"], file=sys.stderr, flush=True)
        if check["outcome"] != "inconclusive" or n == attempts:
            return row


def _record_screens(device, out, duration):
    from . import motion_pixels

    files = []
    for name, scene in (("system", "system-scroll"), ("replay", "fitted-scroll")):
        print(f"{device.platform} screen-{name}", file=sys.stderr, flush=True)
        video = out / f"screen-{name}.mp4"
        rec = device.capture(scene, 1.0 + duration / 1000, screen=video)
        trace = motion_compare.trace(rec, device.platform, device.node)
        write_json(out / f"screen-{name}.json", trace)
        files.append(video)
    a, b = [motion_pixels.inspect(path, device.platform) for path in files]
    return {"reference": a, "candidate": b, "comparison": motion_pixels.compare(a, b)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("platform", choices=motion_compare.PLATFORMS)
    parser.add_argument("--out", required=True, type=Path, help="New private evidence directory")
    parser.add_argument(
        "--example", action="store_true", help="Re-evaluate bundled recordings without starting a device"
    )
    parser.add_argument(
        "--paired-from",
        type=Path,
        metavar="SYSTEM.json",
        help="Fit an existing same-platform upward scroll, then record new live paired trials only",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        choices=range(1, 7),
        help="Number of independent replays and paired rounds (default 3, example 1)",
    )
    parser.add_argument(
        "--attempts",
        type=int,
        choices=range(1, 7),
        help="Maximum attempts per recording including gaps (default 3, example 1)",
    )
    parser.add_argument("--allow-harmony-window", action="store_true")
    parser.add_argument("--allow-unsigned-emulator", action="store_true")
    parser.add_argument(
        "--harmony-component-video",
        action="store_true",
        help="Capture the ArkUI component inside the debug lab. No macOS screen access or final display proof.",
    )
    parser.add_argument(
        "--harmony-window-video",
        action="store_true",
        help="Use ScreenCaptureKit on the disposable emulator window, with existing macOS recording access",
    )
    parser.add_argument(
        "--screens",
        action="store_true",
        help="Also verify two additional silent full-display videos using FFmpeg",
    )
    parser.add_argument(
        "--paired",
        action="store_true",
        help="Check native and replay cards in the same silent video frame, using FFmpeg",
    )
    parser.add_argument(
        "--max-paired-px",
        type=float,
        help="Tighten the paired center Y tolerance, in recorded video pixels. Cannot loosen the default.",
    )
    motion_fit.add_limits(parser)
    parser.set_defaults(channel="y", max_gap_ms=25)
    args = parser.parse_args(argv)
    if args.paired_from:
        if args.example or args.screens:
            parser.error("--paired-from runs live same-frame checks only, without --example or --screens")
        args.paired = True
    if args.max_paired_px is not None and not (args.paired and 0 <= args.max_paired_px < math.inf):
        parser.error("--max-paired-px needs --paired and a nonnegative finite pixel limit")
    if args.platform != "harmony" and (args.allow_harmony_window or args.allow_unsigned_emulator):
        parser.error("HarmonyOS options require the harmony platform")
    videos = args.screens or args.paired
    if args.example and (args.repeat not in (None, 1) or args.attempts not in (None, 1)):
        parser.error("--example contains one recorded replay and one paired trial")
    if args.example and any(
        (args.allow_harmony_window, args.allow_unsigned_emulator, args.harmony_window_video, args.screens)
    ):
        parser.error("--example supports --paired and no live recording or emulator options")
    if args.harmony_window_video and not (videos and args.allow_harmony_window):
        parser.error("--harmony-window-video requires --allow-harmony-window and --paired or --screens")
    if args.harmony_component_video and (
        args.platform != "harmony" or not args.paired or args.screens or args.example or args.harmony_window_video
    ):
        parser.error("--harmony-component-video requires live HarmonyOS --paired or --paired-from only")
    os.umask(0o077)
    out = args.out.expanduser().absolute()
    try:
        limits = motion_fit.cli_limits(args)
        if videos and not media_check.available():
            raise Failure("TOOL_MISSING", "Install FFmpeg and ffprobe with scripts/setup-media.", 3)
        try:
            out.mkdir(mode=0o700)
        except FileExistsError:
            raise Failure("ALREADY_EXISTS", "Choose a new evidence directory.") from None

        def native():
            return motion_native.session(
                args.platform, window=args.allow_harmony_window, unsigned=args.allow_unsigned_emulator
            )

        with contextlib.ExitStack() as stack:
            count = 1 if args.example else 3
            repeats, attempts = args.repeat or count, args.attempts or count
            if args.paired_from:
                ref = motion_compare._read(args.paired_from, args.platform)
                result = experiment(None, out, limits, repeats, attempts, reference=ref)
                ready = result["outcome"] == "incomplete"
                if ready:
                    publish(out, result)
                    device = stack.enter_context(native())
                    device.put(out / result["reference"] / "playback.json")
            else:
                device = Example(args.platform) if args.example else stack.enter_context(native())
                result = experiment(device, out, limits, repeats, attempts)
                ready = result.get("reference") and "playback-changed" not in result["reasons"]
            if videos and ready:
                if args.harmony_component_video:
                    device.enable_component_video()
                for enabled, paired in ((args.paired, True), (args.screens, False)):
                    if enabled:
                        publish(out, {**result, "outcome": "incomplete"})
                        screen_pair(
                            device,
                            out,
                            result,
                            window_video=args.harmony_window_video,
                            paired=paired,
                            max_px=args.max_paired_px,
                        )
        publish(out, result)
        print(encode({"ok": True, "data": {**result, "report": str(out / "run.json")}}))
        return {"passed": 0, "failed": 1}.get(result["outcome"], 3)
    except Failure as exc:
        print(encode({"ok": False, "error": exc.public()}))
        return exc.exit_code
    except (OSError, UnicodeError) as exc:
        print(encode({"ok": False, "error": {"code": "IO_ERROR", "message": str(exc)}}))
        return 4
    except KeyboardInterrupt:
        return 130
