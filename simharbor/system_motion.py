"""Run a native scroll, learn its timing, replay the table, then measure fresh renders."""

import argparse
import contextlib
import hashlib
import math
import os
import shutil
import sys
import tempfile
from pathlib import Path

from vendor.touchrig.apploop import motion

from . import media_check, motion_compare, motion_fit, motion_native
from .common import atomic, encode, write_json
from .errors import Failure
from .motion_example import Example


def experiment(device, out, limits, repeats, attempts, *, reference=None, calibrate=None):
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
                trace = device.trace(label, attempt)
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
            if candidate is None:
                table = motion_fit.calibrate(result, table, calibrate)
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
    if "calibration" in fit:
        summary["calibration"] = fit["calibration"]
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


def screen_pair(
    device, out, result, *, window_video=False, paired=False, max_px=None, exact_pixels=False, same_frame=False
):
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
                check = device.paired(out, max_px, exact_pixels=exact_pixels, same_frame=same_frame)
            else:
                trials = result["pairedAttempts"] = []
                check = _paired_series(
                    device,
                    out,
                    duration,
                    trials,
                    result["attemptsPerCapture"],
                    result["repeats"],
                    max_px,
                    exact_pixels=exact_pixels,
                    same_frame=same_frame,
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


def _paired_series(
    device, out, duration, trials, attempts, repeats, max_px=None, *, exact_pixels=False, same_frame=False
):
    # Report the worst complete round. A later good movie cannot hide a
    # mismatch, nor can missing coverage confer a passing verdict.
    rounds = [
        _paired_capture(
            device,
            out,
            duration,
            trials,
            attempts,
            i + 1,
            max_px,
            exact_pixels=exact_pixels,
            same_frame=same_frame,
        )
        for i in range(repeats)
    ]
    priority = {"failed": 2, "inconclusive": 1, "passed": 0}
    worst = max(rounds, key=lambda r: (priority[r["outcome"]], r.get("peakPx", 0)))
    if not worst.get("captureError"):
        shutil.copyfile(out / (worst["name"] + ".mp4"), out / "screen-paired.mp4")
    return worst


def _paired_capture(
    device, out, duration, trials, attempts, index, max_px=None, *, exact_pixels=False, same_frame=False
):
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
            check = motion_paired.inspect(
                video,
                device.platform,
                device.screen_method,
                max_px,
                exact_pixels=exact_pixels,
                same_frame=same_frame,
            )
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


def _observe_pair(device, name, duration, rgb):
    from . import motion_rgb

    if isinstance(device, Example):
        traces, frames = device.probe(name)
        return traces, frames, None
    frames = rgb_error = None
    if rgb:
        # Retain only lossless central crops. Raw displays stay in
        # this private temporary directory during the capture.
        with tempfile.TemporaryDirectory() as temp:
            ios = device.platform == "ios"
            raw = Path(temp) / ("layers.json" if ios else "frames.gz")
            settle = (1.4 if ios else 0.28) + duration / 1000
            options = {"layers": True} if ios else {"rgb": raw}
            rec = device.capture("paired-scroll", settle, **options)
            try:
                if ios:
                    device.get_layers(rec.recording_id, raw)
                    frames = motion_rgb.load(raw, rec.recording_id, "ios")
                else:
                    frames = motion_rgb.inspect(raw)
            except (Failure, OSError) as exc:
                # Still measure the shared refreshes. An unreadable
                # sidecar must never erase an observed violation.
                rgb_error = exc.code if isinstance(exc, Failure) else "IO_ERROR"
    else:
        rec = device.capture("paired-scroll", 1.4 + duration / 1000)
    traces = []
    for node in (device.node, "lab-replay"):
        trace = motion_compare.trace(rec, device.platform, node)
        traces.append(motion_compare.validate_trace(trace, device.platform))
    return traces, frames, rgb_error


def paired_probes(device, out, result, same_frame, *, rgb=False):
    """Check paired observations on one refresh clock, optionally with lossless RGB evidence."""
    from . import motion_rgb, motion_sync

    trials = result["probeAttempts"] = []
    if result.get("source") != "paired-from":
        result.setdefault("traceOutcome", result["outcome"])
    completed = []
    try:
        for i in range(1, result["repeats"] + 1):
            for j in range(1, result["attemptsPerCapture"] + 1):
                name = f"probes-{i}-{j}"
                print(device.platform, name, file=sys.stderr, flush=True)
                traces, frames, rgb_error = _observe_pair(device, name, result["features"]["durationMs"], rgb)
                for kind, trace in zip(("system", "replay"), traces):
                    require_unique(trace, [*result["runs"], *result.get("pairedAttempts", []), *trials])
                    write_json(out / f"{name}-{kind}.json", trace)
                check = motion_sync.compare(
                    *traces, "y", result["limits"], same_frame=same_frame or rgb, expected=-160
                )
                if rgb_error:
                    check["rgbFailure"] = rgb_error
                    check["reasons"].append("rgb-unavailable")
                    if check["outcome"] != "failed":
                        check["outcome"] = "inconclusive"
                elif rgb:
                    motion_rgb.attach(check, frames)
                    write_json(
                        out / f"{name}-rgb.json",
                        motion_rgb.archive(check["recordingId"], frames, device.platform),
                    )
                write_json(out / f"{name}.json", check)
                atomic(out / f"{name}.html", motion_sync.viewer(check, frames))
                check.pop("points")
                if frames:
                    check["rgb"].pop("runs")
                row = {"name": name, "viewer": True, **check}
                trials.append(row)
                print(name, check["outcome"], *check["reasons"], file=sys.stderr, flush=True)
                if check["outcome"] != "inconclusive":
                    break
            completed.append(row["outcome"])
    except (Failure, OSError, motion.MotionError) as exc:
        code = (
            exc.code
            if isinstance(exc, Failure)
            else ("IO_ERROR" if isinstance(exc, OSError) else "WATCH_QUERY_INVALID")
        )
        result["probeFailure"] = {"code": code}
        completed.append("inconclusive")
        print(f"paired probes unavailable ({code})", file=sys.stderr, flush=True)
    outcome = "failed" if "failed" in completed else "inconclusive" if "inconclusive" in completed else "passed"
    result["probeOutcome"] = outcome
    if outcome != "passed":
        result["reasons"].append("probes")
    if result["outcome"] == "incomplete" or outcome == "failed" or result["outcome"] == "passed":
        result["outcome"] = outcome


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
        "--harmony-compact",
        action="store_true",
        help="Use a disposable 720x1280, 320 dpi phone. Measure a new reference for this profile.",
    )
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
        "--paired-probes",
        action="store_true",
        help="Compare both native view positions on each shared refresh in a separate pass without recording video",
    )
    parser.add_argument(
        "--ios-start",
        choices=("cold", "warm"),
        help="Relaunch before every iOS pair. Warm runs one native scroll before starting the watch.",
    )
    parser.add_argument(
        "--ios-layer-rgb",
        action="store_true",
        help="Compare iOS presentation layers rendered offscreen with exact RGB and watch timestamps.",
    )
    parser.add_argument(
        "--android-rgb",
        action="store_true",
        help="Record raw Android RGB frames during paired probes. Require equal pixels and all five events.",
    )
    parser.add_argument(
        "--max-paired-px",
        type=float,
        help="Tighten the paired center Y tolerance, in recorded video pixels. Cannot loosen the default.",
    )
    motion_fit.add_limits(parser)
    motion_fit.add_calibration(parser)
    parser.set_defaults(channel="y", max_gap_ms=25)
    parser.add_argument(
        "--same-frame",
        action="store_true",
        help="Require onset, 25%%, 50%%, 75%% and sustained arrival in the same recorded frames",
    )
    parser.add_argument(
        "--exact-pixels",
        action="store_true",
        help="Additionally require identical decoded RGB pixels in both halves of the central square",
    )
    args = parser.parse_args(argv)
    if args.ios_layer_rgb:
        if args.platform != "ios" or args.example:
            parser.error("--ios-layer-rgb requires live iOS")
        args.paired_probes = True
    if args.android_rgb:
        if args.platform != "android" or args.example:
            parser.error("--android-rgb requires live Android")
        args.paired_probes = True
    if args.calibrate == "pixel-ms" and args.platform != "android":
        parser.error("--calibrate pixel-ms requires the 160 dpi Android emulator")
    if args.paired_from:
        if args.example or args.screens:
            parser.error("--paired-from runs live same-frame checks only, without --example or --screens")
        if not args.paired_probes:
            args.paired = True
    if args.ios_start and (args.platform != "ios" or args.example or not (args.paired or args.paired_probes)):
        parser.error("--ios-start requires a live iOS paired check")
    if args.max_paired_px is not None and not (args.paired and 0 <= args.max_paired_px < math.inf):
        parser.error("--max-paired-px needs --paired and a nonnegative finite pixel limit")
    if args.exact_pixels and not args.paired:
        parser.error("--exact-pixels needs --paired or --paired-from")
    if args.same_frame and not (args.paired or args.paired_probes):
        parser.error("--same-frame needs --paired, --paired-probes or --paired-from")
    if args.example and args.paired_probes:
        parser.error("--paired-probes requires a new paired recording")
    if args.platform != "harmony" and (args.allow_harmony_window or args.allow_unsigned_emulator):
        parser.error("HarmonyOS options require the harmony platform")
    if args.harmony_compact and (args.example or args.platform != "harmony"):
        parser.error("--harmony-compact requires a live HarmonyOS device")
    videos = args.screens or args.paired
    if args.example and args.calibrate:
        parser.error("A calibrated table needs a new render. Use --paired-from or a live run without --example.")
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
                args.platform,
                window=args.allow_harmony_window,
                unsigned=args.allow_unsigned_emulator,
                compact=args.harmony_compact,
            )

        with contextlib.ExitStack() as stack:
            count = 1 if args.example else 3
            repeats, attempts = args.repeat or count, args.attempts or count
            if args.paired_from:
                ref = motion_compare._read(args.paired_from, args.platform)
                result = experiment(None, out, limits, repeats, attempts, reference=ref, calibrate=args.calibrate)
                ready = result["outcome"] == "incomplete"
                if ready:
                    publish(out, result)
                    device = stack.enter_context(native())
                    device.put(out / result["reference"] / "playback.json")
            else:
                device = Example(args.platform) if args.example else stack.enter_context(native())
                result = experiment(device, out, limits, repeats, attempts, calibrate=args.calibrate)
                ready = result.get("reference") and "playback-changed" not in result["reasons"]
            if args.harmony_compact and (not args.paired_from or ready):
                result["phoneProfile"] = "720x1280-320dpi"
            if args.ios_start and ready:
                device.paired_start = args.ios_start
                result["iosStart"] = args.ios_start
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
                            exact_pixels=args.exact_pixels,
                            same_frame=args.same_frame,
                        )
            if args.paired_probes and ready:
                publish(out, {**result, "outcome": "incomplete"})
                paired_probes(device, out, result, args.same_frame, rgb=args.android_rgb or args.ios_layer_rgb)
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
