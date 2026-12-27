"""Local, single-node motion evidence exchange and three-way curve comparison."""

import bisect
import itertools
import sys
from pathlib import Path

from vendor.touchrig.apploop import motion, watch_store
from vendor.touchrig.apploop.session_protocol import SESSION_ID, SessionError

from . import animation, devices, ios_watch
from .common import atomic, encode, parse_json
from .errors import Failure, require

PLATFORMS = {"ios": ("pt", "CALayer.presentation"), **animation.PLATFORMS}
FORMAT = "simharbor-motion/v1"
BASELINE = parse_json(Path(__file__).with_name("motion-baseline.json").read_text())
DEFAULT_LIMITS = {"durationMs": 80, "curve": 0.08, "maxGapMs": 100, "distance": None}


def register(cmd):
    export = cmd(
        "motion-export", "Export one target from a retained recording to a new local JSON file", box=False
    )
    export.add_argument("platform", choices=PLATFORMS)
    export.add_argument("--name", help="iOS instance")
    export.add_argument("--target", help="HarmonyOS HDC target ID")
    export.add_argument("--bundle", help="HarmonyOS bundle")
    export.add_argument("--recording-id", required=True)
    export.add_argument("--node", required=True)
    export.add_argument("--out", type=Path, required=True)
    compare = cmd(
        "motion-compare", "Compare three motion-export files by direction, duration and curve", box=False
    )
    for platform in PLATFORMS:
        compare.add_argument("--" + platform, type=Path, help="Exported JSON. Missing evidence is inconclusive.")
    compare.add_argument(
        "--baseline", choices=BASELINE["scenes"], help="Check each Y trace against a reviewed MotionLab scene"
    )
    compare.add_argument("--channel", choices=motion.CHANNELS, default="y")
    compare.add_argument(
        "--duration-ms",
        type=float,
        default=DEFAULT_LIMITS["durationMs"],
        help="Maximum duration difference in ms",
    )
    compare.add_argument(
        "--curve", type=float, default=DEFAULT_LIMITS["curve"], help="Maximum normalized progress difference"
    )
    compare.add_argument(
        "--distance", type=float, help="Optional numeric displacement tolerance across logical units"
    )
    compare.add_argument(
        "--max-gap-ms",
        type=float,
        default=DEFAULT_LIMITS["maxGapMs"],
        help="Largest interpolated sampling gap in ms",
    )
    compare.add_argument("--html", type=Path, help="Write a new offline comparison report")


def ios_recording(state, key):
    if "runtime" not in state["config"].get("touchrig", []):
        raise Failure("SDK_DISABLED", "TouchRig runtime is disabled.", 3)
    raw, _ = watch_store._read(devices.path_for(state["name"]), key)
    rec = ios_watch.load(raw)
    require(rec.recording_id == key, "recording identity")
    return rec


def android_recording(device, key):
    if device.state.get("touchrig") is not True:
        raise Failure("SDK_DISABLED", "TouchRig is disabled on this Android instance.", 3)
    return animation.Recordings(device.base / "animation-watch", "android").load(key)


def harmony_recording(device, key):
    from .harmony_watch import directory

    return animation.Recordings(directory(device.target, device.bundle), "harmony").load(key)


def _recording(args):
    key = args.recording_id
    require(SESSION_ID.fullmatch(key), "recording ID")
    if args.platform == "ios":
        require(args.name and not args.target and not args.bundle, "iOS --name only")
        return ios_recording(devices.load(args.name), key)
    if args.platform == "android":
        from .android_device import Device

        require(not any((args.target, args.name, args.bundle)), "no target overrides on Android")
        return android_recording(Device(), key)
    from .harmony_device import Device

    require(args.target and args.bundle and not args.name, "HarmonyOS --target and --bundle")
    return harmony_recording(Device(args.target, args.bundle), key)


def _write(path, data):
    try:
        atomic(path.expanduser(), data, exclusive=True)
    except FileExistsError:
        raise Failure("OUTPUT_EXISTS", "Choose a new output file.") from None


def export(args):
    try:
        result = trace(_recording(args), args.platform, args.node)
    except SessionError as exc:
        raise Failure(exc.code, str(exc), exc.exit_code) from None
    except motion.MotionError as exc:
        raise Failure("WATCH_QUERY_INVALID", str(exc)) from None
    _write(args.out, (encode(result) + "\n").encode())
    return {**result, "samples": len(result["samples"]), "output": str(args.out)}


def trace(rec, platform, selector):
    """A single target's geometry, with no other nodes or storage metadata."""
    node = motion._resolve(rec, selector)
    (rows,) = motion._series(rec, node)
    unit, source = PLATFORMS[platform]
    if platform != "ios":
        source = rec.header["source"]
    result = {
        "format": FORMAT,
        "platform": platform,
        "node": selector,
        "recordingId": rec.recording_id,
        "unit": unit,
        "source": source,
        "reason": rec.reason,
        "truncated": any(line[4] for line in rec.lines),
        "partial": bool(node.added or node.removed is not None),
    }
    samples = []
    for i, goal, shown in rows:
        _, t, _, held, missed = rec.points[i]
        samples.append({"t": t, "value": shown, "goal": goal, "held": held, "missed": missed})
    return {**result, "samples": samples}


def _read(path, platform=None):
    path = path.expanduser()
    require(path.is_file(), "motion evidence file")
    with path.open("rb") as file:
        data = file.read(animation.LIMIT + 1)
    require(len(data) <= animation.LIMIT, "motion evidence up to 2 MiB")
    obj = parse_json(data)
    if platform is None:
        require(type(obj) is dict, "motion evidence object")
        platform = obj.get("platform")
    return validate_trace(obj, platform)


def validate_trace(obj, platform):
    require(
        type(obj) is dict and obj.get("format") == FORMAT and obj.get("platform") == platform,
        "motion evidence platform",
    )
    require(type(platform) is str and platform in PLATFORMS, "motion evidence platform")
    origin = (obj.get("unit"), obj.get("source"))
    require(
        origin == PLATFORMS[platform]
        or (platform == "harmony" and origin == animation.LEGACY_HARMONY)
        or (platform == "android" and origin == animation.AFTER_TRAVERSAL),
        "platform unit and source",
    )
    require(type(obj.get("recordingId")) is str and SESSION_ID.fullmatch(obj["recordingId"]), "recording ID")
    require(type(obj.get("node")) is str and 1 <= len(obj["node"]) <= 256 and obj["node"].isprintable(), "target")
    require(obj.get("reason") in ("stopped", "duration", "background", "limit", "interrupted"), "reason")
    require(all(type(obj.get(k)) is bool for k in ("partial", "truncated")), "motion coverage")
    rows = obj.get("samples")
    require(type(rows) is list and len(rows) <= motion.MAX_SAMPLES, "bounded samples")
    previous = 0
    for index, row in enumerate(rows):
        require(type(row) is dict and set(row) == {"t", "goal", "value", "held", "missed"}, "motion sample")
        require(animation._number(row["t"], previous, 60000), "monotonic time")
        previous = row["t"]
        require(type(row["held"]) is bool and type(row["missed"]) is int and row["missed"] >= 0, "sample flags")
        if row["held"]:
            require(
                platform == "ios"
                and index > 0
                and not row["missed"]
                and row["value"] == rows[index - 1]["value"]
                and row["goal"] == rows[index - 1]["goal"],
                "unchanged iOS hold",
            )
        for field in ("value", "goal"):
            v = row[field]
            if v is not None:
                require(type(v) is dict and set(v) == set(motion.CHANNELS), "geometry channels")
                animation._geometry([v[k] for k in motion.CHANNELS])
    return obj


def _track(raw, channel, max_gap):
    if raw is None:
        return {"reason": "Missing recording", "points": []}
    result = {k: raw[k] for k in ("node", "recordingId", "unit", "source")}

    def missing(reason):
        return {**result, "points": [], "reason": reason}

    rows = raw["samples"]
    if raw["truncated"] or raw["partial"] or raw["reason"] not in ("stopped", "duration"):
        return missing("Interrupted or partial recording")
    if len(rows) < 4 or any(row["value"] is None for row in rows):
        return missing("Missing target samples")
    times = [row["t"] for row in rows]
    values = [row["value"][channel] for row in rows]
    for row in (rows[0], rows[-1]):
        if (
            row["goal"] is not None
            and abs(row["goal"][channel] - row["value"][channel]) > motion._HYSTERESIS[channel]
        ):
            return missing("Initial or final value differs from goal")
    delta = values[-1] - values[0]
    if abs(delta) <= motion._HYSTERESIS[channel]:
        return missing("No net displacement on selected channel")
    # Ignore pre-trigger and post-settle idle periods. Include the last stationary
    # sample before onset, including TouchRig's compressed 'hold' samples.
    moved = [i for i in range(1, len(rows)) if abs(values[i] - values[i - 1]) > motion._FLAT[channel]]
    if not moved or moved[-1] == len(rows) - 1 or times[-1] <= times[moved[-1]]:
        return missing("No stationary sample after motion")
    first, last = moved[0] - 1, moved[-1]
    # A renderer can expose the new destination a tick before the first
    # displacement. Losing that tick can double the apparent first step.
    # Only walk back over a known pending goal, never over unrelated idle time.
    for i in range(first, 0, -1):
        goal = rows[i - 1]["goal"]
        if goal is None or abs(goal[channel] - values[i - 1]) <= motion._HYSTERESIS[channel]:
            break
        if rows[i]["missed"] or (times[i] - times[i - 1] > max_gap and not rows[i]["held"]):
            return missing("Sampling gap after trigger before motion")
    if last - first < 3 or any(row["missed"] for row in rows[first + 1 : last + 1]):
        return missing("Too few samples or missed frames during motion")
    for i in range(first + 1, last + 1):
        gap = times[i] - times[i - 1]
        if gap <= 0 or (gap > max_gap and not rows[i]["held"]):
            return missing("Sampling gap during motion")
    duration = times[last] - times[first]
    points = [
        [(times[i] - times[first]) / duration, (values[i] - values[0]) / abs(delta)]
        for i in range(first, last + 1)
    ]
    if any(a[0] >= b[0] for a, b in zip(points, points[1:])):
        return missing("Sampling gap during motion")
    return {
        **result,
        "startMs": times[first],
        "startValue": values[0],
        "durationMs": duration,
        "delta": delta,
        "samples": len(points),
        "points": points,
    }


def interpolate(points):
    """Piecewise linear interpolation with stationary endpoints."""
    times = [x for x, _ in points]

    def value(t):
        if t <= times[0]:
            return points[0][1]
        if t >= times[-1]:
            return points[-1][1]
        index = bisect.bisect_right(times, t)
        x, y = points[index - 1]
        u, v = points[index]
        return y + (v - y) * ((t - x) / (u - x))

    return value


def curve_delta(left, right):
    f, g = interpolate(left), interpolate(right)
    # The difference between two piecewise-linear traces peaks at a knot of one of them.
    knots = sorted({x for x, _ in left + right})
    return max(((abs(f(x) - g(x)), x) for x in knots), key=lambda item: item[0])


def check_baseline(trace, track, scene):
    """Compare one recorded node against the frozen design, independent of its peers."""
    if trace is None or not track["points"]:
        return {"outcome": "inconclusive", "reasons": [track["reason"]]}
    node = track["node"]
    require(node in BASELINE["scenes"][scene], "matching baseline target")
    curve = BASELINE["curves"][BASELINE["scenes"][scene][node]]
    distance = curve[-1][1]
    expected = [[u, y / abs(distance)] for u, y in curve]
    worst, at = curve_delta(track["points"], expected)
    appearance = BASELINE["appearance"]
    width = appearance["cardWidth" if node == "lab-sheet" else "pairWidth"]
    size = max(
        max(abs(row["value"]["w"] - width), abs(row["value"]["h"] - appearance["height"]))
        for row in trace["samples"]
    )
    errors = {
        "durationMs": abs(track["durationMs"] - BASELINE["durationMs"]),
        "travel": abs(track["delta"] - distance),
        "curve": worst,
        "size": size,
    }
    reasons = [k for k, value in errors.items() if value > BASELINE["limits"][k] + 1e-8]
    return {
        "outcome": "failed" if reasons else "passed",
        "reasons": reasons,
        "expectedDelta": distance,
        "expectedCurve": expected,
        "atProgress": at,
        "errors": errors,
    }


def _pair(tracks, a, b, limits):
    left, right = tracks[a], tracks[b]
    pair = {"platforms": [a, b]}
    if not left["points"] or not right["points"]:
        return {**pair, "outcome": "inconclusive", "reasons": ["incomplete"]}

    worst, at = curve_delta(left["points"], right["points"])
    duration = abs(left["durationMs"] - right["durationMs"])
    distance = abs(abs(left["delta"]) - abs(right["delta"]))
    reasons = []
    if left["delta"] * right["delta"] < 0:
        reasons.append("direction")
    if duration > limits["durationMs"] + 1e-8:
        reasons.append("duration")
    if worst > limits["curve"] + 1e-8:
        reasons.append("curve")
    if limits["distance"] is not None and distance > limits["distance"] + 1e-8:
        reasons.append("distance")
    return {
        **pair,
        "outcome": "failed" if reasons else "passed",
        "reasons": reasons,
        "durationDeltaMs": duration,
        "distanceDelta": distance,
        "maxCurveDelta": worst,
        "atProgress": at,
    }


def compare_traces(traces, channel="y", baseline=None, **options):
    """Compare CLI files and console recordings under the same coverage and tolerance rules."""
    require(len(traces) >= 2 and set(traces) <= PLATFORMS.keys(), "at least two motion traces")
    require(channel in motion.CHANNELS and options.keys() <= DEFAULT_LIMITS.keys(), "motion options")
    limits = {**DEFAULT_LIMITS, **options}
    require(
        all(
            (key == "distance" and value is None) or animation._number(value, 0, sys.float_info.max)
            for key, value in limits.items()
        )
        and limits["maxGapMs"] > 0,
        "motion tolerances",
    )
    if baseline is not None:
        require(type(baseline) is str and baseline in BASELINE["scenes"] and channel == "y", "Y baseline scene")
        nodes = {t["node"] for t in traces.values()}
        require(len(nodes) == 1 and nodes <= BASELINE["scenes"][baseline].keys(), "same baseline target")
        limits["maxGapMs"] = min(limits["maxGapMs"], BASELINE["limits"]["maxGapMs"])
    tracks = {key: _track(traces.get(key), channel, limits["maxGapMs"]) for key in PLATFORMS}
    pairs = [_pair(tracks, a, b, limits) for a, b in itertools.combinations(PLATFORMS, 2)]
    extra = {}
    if baseline is not None:
        checks = {k: check_baseline(traces.get(k), track, baseline) for k, track in tracks.items()}
        extra["baseline"] = {
            "scene": baseline,
            "revision": BASELINE["revision"],
            "durationMs": BASELINE["durationMs"],
            "limits": BASELINE["limits"],
            "checks": checks,
        }
        for pair in pairs:
            if any(checks[k]["outcome"] == "failed" for k in pair["platforms"]):
                pair["outcome"] = "failed"
                pair["reasons"].append("baseline")
    outcomes = {pair["outcome"] for pair in pairs}
    outcome = "failed" if "failed" in outcomes else "inconclusive" if "inconclusive" in outcomes else "passed"
    return {**extra, "outcome": outcome, "channel": channel, "limits": limits, "tracks": tracks, "pairs": pairs}


def compare(args):
    traces = {key: _read(getattr(args, key), key) for key in PLATFORMS if getattr(args, key) is not None}
    report = compare_traces(
        traces,
        args.channel,
        baseline=getattr(args, "baseline", None),
        durationMs=args.duration_ms,
        curve=args.curve,
        distance=args.distance,
        maxGapMs=args.max_gap_ms,
    )
    if args.html:
        template = Path(__file__).with_name("web").joinpath("motion-comparison.html").read_text()
        payload = encode(report).replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
        _write(args.html, template.replace("__MOTION_JSON__", payload).encode())
        report["html"] = str(args.html)
    return report
