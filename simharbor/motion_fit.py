"""Identify a timing law, then verify an independent rendering against the system control."""

import math
from pathlib import Path

from vendor.touchrig.apploop import motion

from . import animation, motion_codegen, motion_compare, motion_curve
from .common import encode, new_directory, write_json
from .errors import require

CLOCKS = ("display", "milliseconds", "pixel-ms")


def register(cmd):
    fit = cmd("motion-fit", "Fit and validate reusable timing functions from a system reference", box=False)
    verify = cmd(
        "motion-verify", "Compare a second rendering with its reference on the actual time axis", box=False
    )
    for parser in (fit, verify):
        parser.add_argument("reference", type=Path, help="One motion-export of the system animation")
    fit.add_argument("--family", choices=("auto", *motion_curve.FAMILIES), default="auto")
    add_calibration(fit)
    verify.add_argument("candidate", type=Path, help="Independent motion-export, same platform")
    for parser in (fit, verify):
        parser.add_argument("--channel", choices=motion.CHANNELS, default="y")
        add_limits(parser, verify=parser is verify)
        parser.add_argument("--out", type=Path, required=True, help="New local report directory")


def add_calibration(parser):
    parser.add_argument(
        "--calibrate",
        choices=CLOCKS,
        help="Calibrate after validation. pixel-ms fits integral Android viscous scrolls at one pixel per dp.",
    )


def add_limits(parser, *, verify=True):
    if verify:
        parser.add_argument("--duration-ms", type=float, default=20, help="Maximum duration difference in ms")
        parser.add_argument("--distance", type=float, help="Maximum displacement difference (1 or 0.01 opacity)")
    parser.add_argument("--peak", type=float, help="Maximum same-time displacement error (2 or 0.02 opacity)")
    parser.add_argument("--curve", type=float, default=0.03, help="Maximum normalized error as a fraction")
    parser.add_argument("--max-gap-ms", type=float, default=50, help="Maximum sampling gap during motion")


def limits_for(channel, *, duration_ms=20, distance=None, peak=None, curve=0.03, max_gap_ms=50):
    # Opacity is a [0, 1] scalar. Lengths use the platform's unit, angles use degrees.
    require(channel in motion.CHANNELS, "motion channel")
    alpha = channel == "opacity"
    limits = {
        "durationMs": duration_ms,
        "distance": (0.01 if alpha else 1) if distance is None else distance,
        "peak": (0.02 if alpha else 2) if peak is None else peak,
        "curve": curve,
        "maxGapMs": max_gap_ms,
    }
    require(all(animation._number(v, 0, 1e10) for v in limits.values()) and max_gap_ms > 0, "motion tolerances")
    return limits


def cli_limits(args):
    return limits_for(
        args.channel,
        duration_ms=getattr(args, "duration_ms", 20),
        distance=getattr(args, "distance", None),
        peak=args.peak,
        curve=args.curve,
        max_gap_ms=args.max_gap_ms,
    )


def _measure(trace, channel, limits):
    raw = motion_compare._track(trace, channel, limits["maxGapMs"])
    result = {k: trace[k] for k in ("platform", "source", "recordingId", "node")}
    if not raw["points"]:
        return {**result, "reason": raw["reason"]}
    samples = raw["points"]
    # motion-compare deliberately preserves direction in units of abs(delta).
    duration, delta = raw["durationMs"], raw["delta"]
    points = [[t * duration, y * abs(delta)] for t, y in samples]
    if any(t1 - t0 < 0.001 for (t0, _), (t1, _) in zip(points, points[1:])):
        return {**result, "reason": "Indistinguishable sample times"}
    if raw["startMs"] <= trace["samples"][0]["t"]:
        return {**result, "reason": "Start the watch before triggering motion"}
    # If the endpoint detection ignored a long, slow drift, the selected
    # interval no longer represents the complete movement. Don't extrapolate.
    tolerance = motion._FLAT[channel]
    if abs(points[0][1]) > tolerance or abs(points[-1][1] - delta) > tolerance:
        return {**result, "reason": "Unstable endpoints"}
    return {
        **result,
        "startValue": raw["startValue"],
        "startMs": raw["startMs"],
        "durationMs": duration,
        "delta": delta,
        "points": points,
    }


def _features(track):
    points, delta = track["points"], track["delta"]
    values = [p / delta for _, p in points]
    velocities = [(b - a) * 1000 / (u - t) for (t, a), (u, b) in zip(points, points[1:])]
    peak = max(range(len(velocities)), key=lambda i: abs(velocities[i]))
    signs = [v > 0 for v in velocities if v != 0]
    return {
        "samples": len(points),
        "durationMs": track["durationMs"],
        "overshoot": max(0, max(values) - 1),
        "initialReverse": max(0, -min(values)),
        "reversals": sum(a != b for a, b in zip(signs, signs[1:])),
        "peakSpeed": abs(velocities[peak]),
        "peakSpeedIntervalMs": [points[peak][0], points[peak + 1][0]],
        "largestGapMs": max(q[0] - p[0] for p, q in zip(points, points[1:])),
        "travel": sum(abs(b - a) for (_, a), (_, b) in zip(points, points[1:])),
    }


def _errors(ref, other):
    a, b = ref["points"], other["points"]
    f, g = motion_compare.interpolate(a), motion_compare.interpolate(b)
    # The residual is linear between consecutive knots of the union. Its peak
    # is attained on a knot, and its squared integral is a quadratic integral.
    residuals = [(t, g(t) - f(t)) for t in sorted({x for x, _ in a + b})]
    at, peak = max(residuals, key=lambda p: abs(p[1]))
    area = math.fsum((u - t) * (x * x + x * y + y * y) / 3 for (t, x), (u, y) in zip(residuals, residuals[1:]))

    def normalized(track):
        return [[x / track["durationMs"], y / abs(track["delta"])] for x, y in track["points"]]

    pair = motion_compare._pair(
        {"a": {**ref, "points": normalized(ref)}, "b": {**other, "points": normalized(other)}},
        "a",
        "b",
        motion_compare.DEFAULT_LIMITS,
    )
    return {
        "durationMs": pair["durationDeltaMs"],
        "distance": pair["distanceDelta"],
        "peak": abs(peak),
        "peakMs": at,
        "rmse": math.sqrt(max(0, area) / residuals[-1][0]),
        "normalizedPeak": pair["maxCurveDelta"],
        "normalizedPeakAt": pair["atProgress"],
    }


def _fit(track, family):
    delta, duration = track["delta"], track["durationMs"]
    normalized = [(t / duration, y / delta) for t, y in track["points"]]
    result = motion_curve.fit(normalized, family)
    model = result.pop("selected")
    if model["family"] == "spring":
        p = model["parameters"]
        omega = p["omega"] * 1000 / duration
        model["unitMass"] = {
            "radiansPerSecond": omega,
            "stiffness": omega**2,
            "damping": 2 * omega * p["dampingRatio"],
        }
    # Resolve at least one knot per 120 Hz refresh for long motions. Short
    # movements get 120 intervals too, even at a steep initial acceleration.
    progress = motion_curve.render(model, min(601, max(121, math.ceil(duration * 0.12) + 1)))
    table = {"format": "simharbor-playback/v1", "durationMs": round(duration, 4), "progress": progress}
    lookup = motion_compare.interpolate([(i / (len(progress) - 1), y) for i, y in enumerate(progress)])
    prediction = {
        "platform": "function",
        "recordingId": None,
        "node": model["family"],
        "durationMs": table["durationMs"],
        "delta": delta,
        # A real display supplies no observations between refreshes. Compare
        # what the exported table predicts at the measured times only.
        "points": [[table["durationMs"] * t, delta * lookup(t)] for t, _ in normalized],
    }
    return {**result, "model": model, "candidate": prediction}, table


def evaluate(ref, candidate, channel, limits, family="auto"):
    """A passing fit describes the table only. Verification always uses a second capture."""
    mode = "fit" if candidate is None else "verify"
    unit = {"opacity": "ratio", "rotation": "°"}.get(channel, ref["unit"])
    a = _measure(ref, channel, limits)
    report = {
        "format": "simharbor-motion-" + mode + "/v1",
        "mode": mode,
        "channel": channel,
        "unit": unit,
        "limits": limits,
        "outcome": "inconclusive",
        "reference": a,
        "model": None,
        "candidates": [],
        "heldIndices": [],
        "candidate": None,
    }
    reason = a.get("reason")
    if candidate is not None:
        require(candidate["platform"] == ref["platform"], "same platform for reference and rendering")
        require(candidate["source"] == ref["source"], "same sampling phase for reference and rendering")
        require(candidate["recordingId"] != ref["recordingId"], "independent recording IDs")
        report["candidate"] = _measure(candidate, channel, limits)
        reason = reason or report["candidate"].get("reason")
    if not reason and len(a["points"]) < 9:
        reason = "Need at least nine samples across reference movement"
    if not reason and candidate is not None and len(report["candidate"]["points"]) < 9:
        reason = "Need at least nine samples across candidate movement"
    if not reason and candidate is None and not 50 <= a["durationMs"] <= 5000:
        reason = "Player requires a 50 to 5000 ms motion"
    if reason:
        return {**report, "reasons": [reason]}, None

    table = None
    checks = []
    if candidate is None:
        fitted, table = _fit(a, family)
        report.update(fitted)
        for split in ("training", "holdout"):
            error = report["model"][split]["maxAbs"]
            if error > limits["curve"] + 1e-8 or error * abs(a["delta"]) > limits["peak"] + 1e-8:
                checks.append(split)
        if any(not -1 <= v <= 2 for v in table["progress"]):
            checks.append("playback-range")
            table = None
    b = report["candidate"]
    report["features"] = _features(a)
    report["candidateFeatures"] = _features(b)
    errors = report["errors"] = _errors(a, b)
    if a["delta"] * b["delta"] < 0:
        checks.append("direction")
    for metric, key in (
        ("durationMs", "durationMs"),
        ("distance", "distance"),
        ("peak", "peak"),
        ("normalizedPeak", "curve"),
    ):
        if errors[metric] > limits[key] + 1e-8:
            checks.append(key)
    return {**report, "reasons": checks, "outcome": "failed" if checks else "passed"}, table


def calibrate(report, table, clock):
    """Optional local correction after model selection. Leave all validation scores intact."""
    if not clock:
        return table
    if report["outcome"] != "passed":
        return None
    require(report["mode"] == "fit" and clock in CLOCKS, "fit calibration clock")
    track = report["reference"]
    points, delta, duration = track["points"], track["delta"], track["durationMs"]
    count = len(points) - 1
    # Preserve regularly spaced refreshes as knots when the playback budget
    # allows it. For clocks with integer ticks prioritize millisecond knots.
    if clock in ("milliseconds", "pixel-ms"):
        intervals = min(600, round(duration))
        anchors = [(round(t) / round(duration), y / delta) for t, y in points]
        output_duration = round(duration)
    else:
        intervals = (600 // count) * count if count <= 600 else 600
        anchors = [(t / duration, y / delta) for t, y in points]
        output_duration = table["durationMs"]
    anchors[0], anchors[-1] = (0, 0), (1, 1)
    pixel_model = None
    if clock == "pixel-ms":
        require(
            track["platform"] == "android"
            and report["channel"] in ("x", "y")
            and report["model"]["family"] == "viscous",
            "Android viscous scroll on an integer pixel grid",
        )
        progress, pixel_model = motion_curve.pixel_clock(anchors, output_duration, abs(delta))
    else:
        progress = motion_curve.calibrate(report["model"], anchors, intervals)
    require(all(-1 <= v <= 2 for v in progress), "calibrated playback range")
    lookup = motion_compare.interpolate([(i / intervals, y) for i, y in enumerate(progress)])
    report["calibration"] = {
        "clock": clock,
        **({"pixelModel": pixel_model} if pixel_model else {}),
        "durationMs": output_duration,
        "usesAllReferenceSamples": True,
        "samples": len(anchors),
        "knots": len(progress),
        "referencePeak": max(abs(lookup(t) - y) * abs(delta) for t, y in anchors),
    }
    return {**table, "durationMs": output_duration, "progress": progress}


def bundle(report, table=None):
    html = None
    if report["outcome"] != "inconclusive":
        template = Path(__file__).with_name("web").joinpath("motion-fit.html").read_text(encoding="utf-8")
        payload = encode(report).replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
        html = template.replace("__MOTION_JSON__", payload)
    sources = motion_codegen.sources(table) if table is not None else {}
    return {"report": report, "html": html, "playback": table, "sources": sources}


def save(out, report, table=None):
    name = "fit.json" if report["mode"] == "fit" else "verification.json"
    with new_directory(out) as stage:
        files = bundle(report, table)
        write_json(stage / name, report)
        if files["html"] is not None:
            (stage / "index.html").write_text(files["html"], encoding="utf-8")
        if table is not None:
            write_json(stage / "playback.json", table)
            for filename, code in files["sources"].items():
                (stage / filename).write_text(code, encoding="utf-8")
    # Keep CLI output small for agents. Full sample series and all candidates are in the report.
    summary = {
        k: v for k, v in report.items() if k not in ("reference", "candidate", "candidates", "heldIndices")
    }
    return {**summary, "report": str(out / name), "files": sorted(p.name for p in out.iterdir())}


def handle(args):
    limits = cli_limits(args)
    ref = motion_compare._read(args.reference)
    candidate = motion_compare._read(args.candidate) if args.cmd == "motion-verify" else None
    report, table = evaluate(ref, candidate, args.channel, limits, getattr(args, "family", "auto"))
    table = calibrate(report, table, getattr(args, "calibrate", None))
    return save(args.out.expanduser(), report, table)
