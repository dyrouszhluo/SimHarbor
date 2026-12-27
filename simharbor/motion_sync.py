"""Compare two co-observed controls on their original refresh timeline."""

import math
from pathlib import Path

from vendor.touchrig.apploop import motion

from . import motion_compare, motion_fit
from .common import encode
from .errors import Failure, require


def register(cmd):
    parser = cmd("motion-sync", "Check two distinct nodes exported from the same recording", box=False)
    parser.add_argument("system", type=Path)
    parser.add_argument("replica", type=Path)
    parser.add_argument("--channel", choices=motion.CHANNELS, default="y")
    parser.add_argument("--peak", type=float, help="Maximum absolute difference at any shared refresh")
    parser.add_argument("--max-gap-ms", type=float, default=25)
    parser.add_argument(
        "--same-frame", action="store_true", help="Also require all five events on the same ticks"
    )
    parser.add_argument("--out", type=Path, help="New JSON file with per-tick measurements")
    parser.add_argument("--html", type=Path, help="New standalone viewer for the paired observations")
    parser.add_argument(
        "--rgb-frames",
        type=Path,
        help="Recheck Android screen RGB or iOS offscreen layer crops from this recording. Implies --same-frame.",
    )


def handle(args):
    system = motion_compare._read(args.system)
    replica = motion_compare._read(args.replica, system["platform"])
    limits = motion_fit.limits_for(args.channel, peak=args.peak, max_gap_ms=args.max_gap_ms)
    result = compare(system, replica, args.channel, limits, same_frame=args.same_frame or bool(args.rgb_frames))
    frames = None
    if args.rgb_frames:
        from . import motion_rgb

        frames = motion_rgb.load(args.rgb_frames, result["recordingId"], result["platform"])
        motion_rgb.attach(result, frames)
    outputs = [p.expanduser() for p in (args.out, args.html) if p]
    # Check both paths before publishing either file. Every write also uses
    # exclusive creation in case a different process wins the race.
    for path in outputs:
        if path.exists() or path.is_symlink():
            raise Failure("OUTPUT_EXISTS", "Choose a new output file.")
        require(path.parent.is_dir(), "existing output directory")
    require(len({p.resolve() for p in outputs}) == len(outputs), "different JSON and HTML output paths")
    if args.html:
        motion_compare._write(args.html, viewer(result, frames))
    if args.out:
        motion_compare._write(args.out, (encode(result) + "\n").encode())
        result["output"] = str(args.out)
    if args.html:
        result["html"] = str(args.html)
    result.pop("points")
    result.pop("gaps", None)
    if frames:
        result["rgb"].pop("runs")
    return result


def viewer(result, frames=None):
    if frames:
        result = {**result, "images": [row["png"] for row in frames]}
    template = Path(__file__).with_name("web").joinpath("motion-sync.html").read_text(encoding="utf-8")
    payload = encode(result).replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    return template.replace("__SYNC_JSON__", payload).encode()


def compare(system, replica, channel, limits, *, same_frame=False, expected=None):
    """Never align the starts or subtract a constant offset. Every sample has one clock."""
    require(
        all(system[k] == replica[k] for k in ("recordingId", "platform", "unit", "source"))
        and system["node"] != replica["node"],
        "two different targets in one recording",
    )
    result = {
        "format": "simharbor-motion-sync/v1",
        "recordingId": system["recordingId"],
        "platform": system["platform"],
        "source": system["source"],
        "unit": {"opacity": "ratio", "rotation": "°"}.get(channel, system["unit"]),
        "system": system["node"],
        "replica": replica["node"],
        "channel": channel,
        "sameFrame": same_frame,
        "limits": {"peak": limits["peak"], "maxGapMs": limits["maxGapMs"]},
        "points": [],
        "reasons": [],
        "outcome": "inconclusive",
    }
    a, b = (motion_fit._measure(raw, channel, limits) for raw in (system, replica))
    for label, track in (("System", a), ("Replay", b)):
        if "reason" in track:
            result["reasons"].append(f"{label}: {track['reason']}")
    left, right = system["samples"], replica["samples"]
    if len(left) != len(right) or any(x[k] != y[k] for x, y in zip(left, right) for k in ("t", "held", "missed")):
        result["reasons"].append("Unmatched refresh timestamps")
        return result
    times = [r["t"] for r in left]
    if any(t <= prev for prev, t in zip(times, times[1:])):
        result["reasons"].append("Indistinguishable sample times")
        return result

    def insufficient():
        # Missing ticks cannot establish agreement. They also cannot erase a
        # mismatch on an actual shared tick, e.g. a stalled UI replay while
        # the system compositor keeps scrolling.
        if any(trace["partial"] or trace["truncated"] for trace in (system, replica)):
            return result
        observed = [
            [x["t"], x["value"][channel], y["value"][channel]]
            for x, y in zip(left, right)
            if x["value"] is not None and y["value"] is not None
        ]
        if observed:
            peak, at = max((abs(x - y), t) for t, x, y in observed)
            result.update(points=observed, samples=len(observed), observedPeak=peak, observedPeakMs=at)
            pos = {t: i for i, t in enumerate(times)}
            result["gaps"] = [
                [x[0], y[0]]
                for x, y in zip(observed, observed[1:])
                if pos[x[0]] + 1 != pos[y[0]]
                or left[pos[y[0]]]["missed"]
                or (y[0] - x[0] > limits["maxGapMs"] and not left[pos[y[0]]]["held"])
            ]
            if peak > limits["peak"]:
                result["reasons"].append("peak")
                result["outcome"] = "failed"
        return result

    if result["reasons"]:
        return insufficient()

    i, j = times.index(a["startMs"]), times.index(b["startMs"])
    end_a = i + len(a["points"]) - 1
    end_b = j + len(b["points"]) - 1
    first, last = min(i, j), max(end_a, end_b)
    if any(
        left[k]["missed"] or (times[k] - times[k - 1] > limits["maxGapMs"] and not left[k]["held"])
        for k in range(first + 1, last + 1)
    ):
        result["reasons"].append("Sampling gap during motion")
        return insufficient()

    def mark(label, x, y):
        return {
            "event": label,
            "systemMs": times[x],
            "replayMs": times[y],
            "frameDifference": y - x,
            "timeDifferenceMs": times[y] - times[x],
        }

    points = [[times[k], left[k]["value"][channel], right[k]["value"][channel]] for k in range(first, last + 1)]
    marks = [mark("onset", i + 1, j + 1)]
    for percent in (25, 50, 75):
        target = a["startValue"] + a["delta"] * percent / 100
        hits = [
            next((first + k for k, p in enumerate(points) if (p[c] - target) * a["delta"] >= 0), None)
            for c in (1, 2)
        ]
        if None not in hits:
            marks.append(mark(str(percent) + "%", *hits))
    marks.append(mark("settle", end_a, end_b))
    peak, peak_at = max((abs(x - y), t) for t, x, y in points)
    result.update(
        points=points,
        samples=len(points),
        peak=peak,
        peakMs=peak_at,
        rmse=math.sqrt(math.fsum((x - y) ** 2 for _, x, y in points) / len(points)),
        events=marks,
        systemDelta=a["delta"],
        replayDelta=b["delta"],
    )
    if expected is not None:
        result["limits"].update(expected=expected, distance=limits["distance"])
        if any(abs(c["delta"] - expected) > limits["distance"] for c in (a, b)):
            result["reasons"].append("distance")
    if a["delta"] * b["delta"] < 0:
        result["reasons"].append("direction")
    if peak > limits["peak"]:
        result["reasons"].append("peak")
    if same_frame and (len(marks) != 5 or any(m["frameDifference"] for m in marks)):
        result["reasons"].append("frame-mismatch")
    result["outcome"] = "failed" if result["reasons"] else "passed"
    return result
