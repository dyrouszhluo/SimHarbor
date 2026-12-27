"""Independent screen evidence for Motion Lab's blue scroll card. No probe data or model input."""

import math
import subprocess
import threading
from bisect import bisect_right
from pathlib import Path
from statistics import median

from . import media_check, motion_video
from .errors import Failure, require

# Only reduce horizontal resolution. Resizing the vertical axis can turn a
# subpixel gap into a one-pixel failure. Stream one central square at a time.
W = 192
MAX_GAP_MS = 50
MIN_POINTS = 8
SETTLE_MS = 50
MAX_HELD_JUMP = 0.12


def _frames(path, count, filters, size, pixel_format="rgb24"):
    cmd = [
        media_check.tool("ffmpeg"),
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-threads",
        "2",
        "-filter_threads",
        "1",
        *media_check.local_input(path),
        "-map",
        "0:v:0",
        "-an",
        "-vf",
        filters,
        "-frames:v",
        str(count + 1),
        "-vsync",
        "0",
        "-pix_fmt",
        pixel_format,
        "-f",
        "rawvideo",
        "-threads",
        "1",
        "pipe:1",
    ]
    # Stream instead of retaining thousands of decompressed frames. Never fabricate CFR frames.
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        timer = threading.Timer(120, proc.kill)
        timer.start()
        try:
            for _ in range(count):
                frame = proc.stdout.read(size)
                if len(frame) != size:
                    raise Failure("INVALID_MEDIA", "Missing decoded screen frame.", 1)
                yield frame
            if proc.stdout.read(1) or proc.wait() != 0:
                raise Failure("INVALID_MEDIA", "Screen frame count differs from the video timestamps.", 1)
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


def _blue(rgb, x, y):
    i = (y * W + x) * 3
    r, g, b = rgb[i : i + 3]
    return r < 105 and 40 <= g <= 165 and b >= 160 and b - g > 70 and b - r > 110


def _edge(rgb, columns, edge, step):
    # Integrate partial coverage across the actual video rows. Prefer luma to
    # red alone because the latter shares chroma between adjacent YUV420 rows.
    def level(y):
        total = 0
        for x in columns:
            i = (y * W + x) * 3
            total += 77 * rgb[i] + 150 * rgb[i + 1] + 29 * rgb[i + 2]
        return total / (256 * len(columns))

    outside = level(edge - 3 * step)
    inside = level(edge + 3 * step)
    if outside < 180 or inside > 140:
        return None
    mass = sum(max(0, min(1, (outside - level(y)) / (outside - inside))) for y in range(edge - 2, edge + 2))
    return edge + step * (2 - mass)


def _card(rgb, top, bottom, center=W // 2, radius=W // 2):
    y = (top + bottom) // 2
    # The white dot splits the central row into two long, nearly symmetric blue runs.
    row = [x for x in range(center - radius, center + radius) if _blue(rgb, x, y)]
    if not row:
        return None
    left, right = row[0], row[-1] + 1
    width = right - left
    height = (bottom - top) * W / (len(rgb) // (W * 3))
    if not (0.18 * W <= width <= 0.75 * W and 3.85 <= width / height <= 5.0):
        return None
    if abs((left + right) / 2 - center) > 0.02 * W or not 0.87 <= len(row) / width <= 0.97:
        return None
    i = (y * W + center) * 3
    if min(rgb[i : i + 3]) < 190:
        return None
    # Check that the white spot is enclosed by blue and both outer corners are rounded.
    if not all(_blue(rgb, center, k) for k in (top + (y - top) // 2, bottom - (bottom - y) // 2)):
        return None
    if any(_blue(rgb, x, top + 1) for x in (left, right - 1)):
        return None
    columns = [center + sign * j for sign in (-1, 1) for j in range(width // 8, width // 3)]
    a, b = _edge(rgb, columns, top, 1), _edge(rgb, columns, bottom, -1)
    if a is None or b is None:
        return None
    return (a + b) / 2, width


def _detect(rgb, center=W // 2, radius=W // 2):
    # Scan away from the white dot, then verify the complete shape. Ambiguous
    # frames cannot supply a unique card position.
    matches = []
    start = None
    for y in range(3, len(rgb) // (W * 3) - 3):
        if _blue(rgb, center - 10, y) and _blue(rgb, center + 10, y):
            if start is None:
                start = y
        elif start is not None:
            if y - start >= 12:
                card = _card(rgb, start, y, center, radius)
                if card:
                    matches.append(card)
            start = None
    return matches[0] if len(matches) == 1 else None


def inspect(path, platform):
    """Locate the first visible motion and return [relative ms, absolute center Y in px] samples."""
    info, (track,) = _locate(path, platform, [(W // 2, W // 2)])
    return _track(info, platform, track)


def _locate(path, platform, windows):
    require(platform in motion_video.PLATFORMS, "screen platform")
    file = Path(path)
    require(
        file.is_file() and not file.is_symlink() and file.stat().st_size <= motion_video.MAX_BYTES, "screen movie"
    )
    info = motion_video.index_movie(file)
    width, height = info["width"], info["height"]
    side = min(width, height) // 2 * 2
    require(side >= 160, "screen dimensions")
    x, y = (width - side) // 4 * 2, (height - side) // 4 * 2
    detections = [[] for _ in windows]
    filters = f"crop={side}:{side}:{x}:{y},scale={W}:{side}:flags=area"
    for frame in _frames(file, len(info["ptsMs"]), filters, W * side * 3):
        for track, (center, radius) in zip(detections, windows):
            card = _detect(frame, center, radius)
            track.append(None if card is None else (y + card[0], card[1] * side / W))
    return info, detections


def different_pixels(frame, side):
    """Compare RGB pixels without moving either side. H.264 decodes to opaque RGBA."""
    pixels = memoryview(frame).cast("I")
    half = side // 2
    total = 0
    for row in range(0, side * side, side):
        left = pixels[row : row + half]
        right = pixels[row + half : row + side]
        if left != right:
            total += sum(a != b for a, b in zip(left, right))
    return total


def compare_pixels(path, info, points):
    """Reread the exact decoded frame interval at full resolution, including its two bookends."""
    times = info["ptsMs"]
    first = times.index(points[0][0])
    end = first + len(points)
    require(first > 0 and times[first:end] == [p[0] for p in points], "contiguous presentation frames")
    # Include the stationary start and one real frame after the last movement
    # if the encoder emitted it. A held frame is never counted twice.
    start, stop = first - 1, min(end + 1, len(times))
    side = min(info["width"], info["height"]) // 2 * 2
    x, y = (info["width"] - side) // 4 * 2, (info["height"] - side) // 4 * 2
    count, area = stop - start, side * side // 2
    if side > 4096 or count * area > 96000000:
        return {"outcome": "inconclusive", "reason": "pixel-budget"}
    filters = f"trim=start_frame={start}:end_frame={stop},crop={side}:{side}:{x}:{y}"
    frames = _frames(path, count, filters, 8 * area, "rgba")
    differences = [different_pixels(frame, side) for frame in frames]
    worst = differences.index(max(differences))
    return {
        "outcome": "failed" if any(differences) else "passed",
        "region": [x, y, side, side],
        "pixelsPerHalf": area,
        "framesCompared": count,
        "framesDifferent": sum(value > 0 for value in differences),
        "maxChangedPixels": differences[worst],
        "peakPtsMs": times[start + worst],
        "samples": list(zip(times[start:stop], differences)),
    }


def _track(info, platform, detections):
    times = info["ptsMs"]
    seen = [d for d in detections if d]
    result = {
        "platform": platform,
        "unit": "px",
        "width": info["width"],
        "height": info["height"],
        "frameCount": len(times),
        "detectedFrames": len(seen),
        "videoDurationMs": info["durationMs"],
        "limits": {"maxGapMs": MAX_GAP_MS, "minPoints": MIN_POINTS, "settleMs": SETTLE_MS},
        "outcome": "inconclusive",
        "reasons": [],
        "points": [],
        "trajectoryObserved": False,
    }

    def stop(reason, outcome="inconclusive"):
        result.update(outcome=outcome, reasons=[reason])
        return result

    if not seen:
        return stop("No unique blue card with a white center was visible.")
    width = median(d[1] for d in seen)
    center = info["height"] / 2
    travel = width * 160 / 176
    noise = max(1.0, 0.003 * width)
    result.update(cardWidthPx=width, expectedTravelPx=travel)
    result["limits"].update(onsetPx=noise, travelTolerancePx=0.05 * travel, maxHeldJumpPx=MAX_HELD_JUMP * travel)
    # Ignore the idle sheet, which starts ABOVE the window center.
    start = next(
        (i for i, d in enumerate(detections) if d and abs(d[0] - center - travel / 2) < width * 0.15), None
    )
    if start is None:
        return stop("The initial card below the window center was not captured.")
    end = start
    while end + 1 < len(times) and detections[end + 1] is not None:
        end += 1
    positions = [d[0] for d in detections[start : end + 1]]
    base = positions[0]
    moved = next((i for i, y in enumerate(positions) if abs(y - base) > noise), None)
    if moved is None:
        # A small number of held images is not proof that the display froze.
        if (
            end - start >= MIN_POINTS
            and times[end] - times[start] >= 250
            and end == len(times) - 1
            and all(times[i] - times[i - 1] <= MAX_GAP_MS for i in range(start + 1, end + 1))
        ):
            return stop("The card stayed at its starting position.", "failed")
        return stop("Insufficient continuous screen evidence of movement.")
    first = start + moved
    result.update(
        anchorPtsMs=times[first - 1],
        onsetPtsMs=times[first],
        startYpx=base,
        onsetGapMs=round(times[first] - times[first - 1], 4),
        startHoldMs=round(times[first] - times[start], 4),
    )
    finish = end
    while finish > first and abs(detections[finish - 1][0] - positions[-1]) <= noise:
        finish -= 1
    until = times[end + 1] if end + 1 < len(times) else info["durationMs"]
    final = median(d[0] for d in detections[finish : end + 1])
    points = [[round(times[i] - times[first], 4), round(detections[i][0], 4)] for i in range(first, finish + 1)]
    gap = max((b[0] - a[0] for a, b in zip(points, points[1:])), default=0)
    result.update(
        motionFrames=len(points),
        endPtsMs=times[finish],
        endHoldMs=round(until - times[finish], 4),
        endHoldObserved=until - times[finish] >= SETTLE_MS,
        lastStepPx=abs(final - detections[finish - 1][0]),
        travelErrorPx=abs(final - base + travel),
        durationMs=points[-1][0],
        endYpx=final,
        deltaPx=final - base,
        maxGapMs=round(gap, 4),
        points=points,
    )
    if result["startHoldMs"] < SETTLE_MS:
        return stop("No stable starting interval before the first visible movement.")
    # A long VFR hold can precede a clearly observed onset. Do not count the
    # held image as repeated samples, or accept a big jump across that gap.
    if result["onsetGapMs"] > MAX_GAP_MS and abs(positions[moved] - base) > MAX_HELD_JUMP * travel:
        return stop("The first visible movement skipped part of the trajectory after a long hold.")
    if len(points) < MIN_POINTS or gap > MAX_GAP_MS:
        return stop("Too few motion frames or a long gap between visible positions.")
    if any(abs(d[1] - width) > width * 0.05 for d in detections[start : end + 1]):
        return stop("The detected card changed size.")
    result["trajectoryObserved"] = True
    if not result["endHoldObserved"]:
        return stop("No stable final interval after motion.")
    if result["travelErrorPx"] > result["limits"]["travelTolerancePx"]:
        return stop("The visible card did not travel upward by the expected distance.", "failed")
    result["outcome"] = "passed"
    return result


def _at(points, t):
    i = bisect_right(points, [t, math.inf])
    if i == len(points):
        return points[-1][1]
    x, a = points[i - 1]
    y, b = points[i]
    return a + (b - a) * (t - x) / (y - x)


def compare(a, b):
    """Compare two independently observed onsets without clock stretching or phase search."""
    result = {"unit": "px", "outcome": "inconclusive", "reasons": []}
    if any(a[k] != b[k] for k in ("platform", "width", "height")):
        result["reasons"].append("The screens must have matching platforms and dimensions.")
        return result
    for label, track in (("Reference", a), ("Replay", b)):
        result["reasons"].extend(label + ": " + reason for reason in track["reasons"])
    if "failed" in (a["outcome"], b["outcome"]):
        result["outcome"] = "failed"
    if not a["trajectoryObserved"] or not b["trajectoryObserved"]:
        return result
    # Allow two pixels of encoding noise plus about one 60 Hz frame of travel
    # near the fastest part of a 300 ms ease-in-out. Do not adjust the timestamps.
    travel = a["expectedTravelPx"]
    limits = {"peakPx": 2 + 0.10 * travel, "endpointPx": 2 + 0.01 * travel, "durationMs": 35}
    times = sorted({t for track in (a, b) for t, _ in track["points"]})
    # Do not extrapolate a final hold that was never captured. The partial
    # measurements describe the overlap only and cannot confer a passing verdict.
    observed_only = not (a["endHoldObserved"] and b["endHoldObserved"])
    if observed_only:
        cutoff = min(a["durationMs"], b["durationMs"])
        times = [t for t in times if t <= cutoff]
    residual = [[t, _at(b["points"], t) - _at(a["points"], t)] for t in times]
    peak_t, peak = max(residual, key=lambda pair: abs(pair[1]))
    endpoint = max(abs(a[key] - b[key]) for key in ("startYpx", "endYpx"))
    duration = abs(a["durationMs"] - b["durationMs"])
    result.update(
        limits=limits,
        observedOnly=observed_only,
        comparisonEndMs=times[-1],
        peakMs=peak_t,
        peakPx=abs(peak),
        endpointDeltaPx=endpoint,
        durationDeltaMs=duration,
        rmsePx=math.sqrt(sum(e * e for _, e in residual) / len(residual)),
        residual=residual,
    )
    if observed_only:
        return result
    if abs(peak) > limits["peakPx"]:
        result["reasons"].append("The same-time card position exceeds the pixel tolerance.")
    if endpoint > limits["endpointPx"]:
        result["reasons"].append("The start or end position differs.")
    if duration > limits["durationMs"]:
        result["reasons"].append("The visible motion durations differ.")
    result["outcome"] = "failed" if result["reasons"] else "passed"
    return result
