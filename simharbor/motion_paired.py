"""Compare a system control and a replica in the very same decoded display frames."""

import math

from . import motion_pixels
from .errors import require

# The switch to a common clock removes any reason to allow an entire frame's
# travel. Allow two physical pixels for image measurement + 2/160 of the travel.
DETECTION_PX = 2.0
STEP_FRACTION = 2.0 / 160


def inspect(path, platform, method, max_px=None):
    radius = motion_pixels.W // 4
    info, tracks = motion_pixels._locate(path, platform, [(radius, radius), (3 * radius, radius)])
    return {**compare(info, platform, *tracks, max_px=max_px), "method": method}


def _crossings(points, reference):
    """First frame at each shared Y. A diagnostic only, never an alignment transform."""
    start, delta = reference["startYpx"], reference["deltaPx"]
    result = []
    for percent in (25, 50, 75):
        y = start + delta * percent / 100
        hits = [next((i for i, p in enumerate(points) if p[col] <= y), None) for col in (1, 2)]
        if None in hits:
            continue
        first, second = hits
        t, u = points[first][0], points[second][0]
        result.append(
            {
                "percent": percent,
                "yPx": round(y, 4),
                "systemPtsMs": t,
                "replayPtsMs": u,
                "frameDifference": second - first,
                "timeDifferenceMs": round(u - t, 4),
            }
        )
    return result


def compare(info, platform, left, right, *, max_px=None):
    """No phase selection, time normalization, interpolation or synthetic frames."""
    times = info["ptsMs"]
    if max_px is not None:
        require(type(max_px) in (int, float) and 0 <= max_px < math.inf, "nonnegative finite pixel limit")
    pairs = [(t, a[0], b[0]) if a and b else None for t, a, b in zip(times, left, right)]
    result = {
        "unit": "px",
        "platform": platform,
        "width": info["width"],
        "height": info["height"],
        "frameCount": len(times),
        "detectedFrames": sum(pair is not None for pair in pairs),
        "limits": {"maxGapMs": motion_pixels.MAX_GAP_MS, "minPoints": motion_pixels.MIN_POINTS},
        "outcome": "inconclusive",
        "reasons": [],
        "points": [],
    }
    if max_px is not None:
        result["limits"]["requestedPeakPx"] = max_px
    reference = motion_pixels._track(info, platform, left)
    replica = motion_pixels._track(info, platform, right)
    for name, track in (("System", reference), ("Replay", replica)):
        result["reasons"].extend(f"{name}: {reason}" for reason in track["reasons"])
        if track["outcome"] == "failed":
            result["outcome"] = "failed"
    if result["reasons"]:
        return result

    distance = reference["expectedTravelPx"]
    default = DETECTION_PX + STEP_FRACTION * distance
    limit = default if max_px is None else min(default, max_px)
    result["limits"]["defaultPeakPx"] = default
    result["limits"]["peakPx"] = limit
    # Inspect both cards from before either moves to after BOTH have settled.
    # Use the same video index even when only one side has started.
    first = min(times.index(t["onsetPtsMs"]) for t in (reference, replica))
    last = max(times.index(t["endPtsMs"]) for t in (reference, replica))
    if first == 0 or any(p is None for p in pairs[first - 1 : last + 1]):
        result["reasons"].append("Missing a card during the shared interval.")
        return result
    points = [[t, round(x, 4), round(y, 4)] for t, x, y in pairs[first : last + 1]]
    gap = max((b[0] - a[0] for a, b in zip(points, points[1:])), default=0)
    result.update(maxGapMs=round(gap, 4), firstPtsMs=points[0][0], endPtsMs=points[-1][0], points=points)
    if gap > motion_pixels.MAX_GAP_MS:
        result["reasons"].append("A long gap separates the two card movements.")
        return result
    peak = max(points, key=lambda row: abs(row[1] - row[2]))
    result.update(
        startErrorPx=abs(reference["startYpx"] - replica["startYpx"]),
        endErrorPx=abs(reference["endYpx"] - replica["endYpx"]),
        deltaSystemPx=reference["deltaPx"],
        deltaReplayPx=replica["deltaPx"],
        peakPtsMs=peak[0],
        peakPx=abs(peak[1] - peak[2]),
        crossings=_crossings(points, reference),
        overLimitFrames=sum(abs(x - y) > limit for _, x, y in points),
        rmsePx=math.sqrt(math.fsum((x - y) ** 2 for _, x, y in points) / len(points)),
    )
    if abs(reference["cardWidthPx"] - replica["cardWidthPx"]) > 0.05 * reference["cardWidthPx"]:
        result["reasons"].append("Card sizes differ.")
    for metric in ("peakPx", "startErrorPx", "endErrorPx"):
        if result[metric] > limit:
            result["reasons"].append(metric)
    result["outcome"] = "failed" if result["reasons"] else "passed"
    return result
