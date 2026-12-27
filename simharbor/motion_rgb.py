"""Exact comparisons of Android screen frames and iOS offscreen layer crops."""

import base64
import gzip
import hashlib
import math
import struct
import zlib
from typing import NamedTuple

from .android_screen import _RGB_LIMIT, _RGB_PACKED
from .common import parse_json
from .errors import Failure, require
from .pngcodec import decode_png, encode_png

WIDTH, HEIGHT = 412, 892
ROW = WIDTH * 3
TOP = (HEIGHT - WIDTH) // 2
SIZE = ROW * HEIGHT
HEADER = struct.Struct("<5I")


class _Plane(NamedTuple):
    format: str
    width: int
    top: int
    scale: int
    limit: int
    clock: str
    node: str

    @property
    def region(self):
        return [0, self.top, self.width, self.width]


ANDROID = _Plane(
    "simharbor-motion-rgb-frames/v1",
    WIDTH,
    TOP,
    1,
    (_RGB_LIMIT - 1) // (SIZE + HEADER.size),
    "UIThread.afterTraversal",
    "lab-scroll",
)
IOS = _Plane("simharbor-ios-layers/v1", 1206, 708, 3, 28, "CALayer.presentation", "lab-sheet")


def _plane(platform):
    require(platform in ("android", "ios"), "Android screen or iOS layer evidence")
    return IOS if platform == "ios" else ANDROID


def _crops(path):
    # AOSP FrameOutput writes packet length (excluding that field), width,
    # height, stride and RGB_888, then the actual bytes. There are no PTS.
    require(0 < path.stat().st_size < _RGB_PACKED, "bounded compressed Android RGB stream")
    try:
        with gzip.open(path, "rb") as stream:
            count = 0
            while header := stream.read(HEADER.size):
                count += 1
                require(
                    count * (SIZE + HEADER.size) < _RGB_LIMIT
                    and len(header) == HEADER.size
                    and HEADER.unpack(header) == (SIZE + 16, WIDTH, HEIGHT, ROW, 3),
                    "complete Android 412x892 RGB_888 frame",
                )
                frame = stream.read(SIZE)
                require(len(frame) == SIZE, "complete Android RGB pixels")
                yield frame[TOP * ROW : (TOP + WIDTH) * ROW]
            require(count, "at least one Android RGB frame")
    except (EOFError, gzip.BadGzipFile, zlib.error):
        raise Failure("RECORDING_FAILED", "Incomplete compressed Android RGB stream.", 3) from None


def _center(rgb, x, plane):
    # Confirm that the card spans both sides of the white dot. These color
    # bands locate the fixture only. The equality test below uses all bytes.
    width, scale = plane.width, plane.scale
    centers = []
    for col in (x - 30 * scale, x + 30 * scale):
        rows = []
        for y in range(width):
            i = y * width * 3 + col * 3
            r, g, b = rgb[i : i + 3]
            if r < 105 and 40 <= g <= 165 and b - g > 70 and b - r > 110:
                rows.append(y)
        if not (abs(40 * scale - len(rows)) <= 1 and rows[-1] - rows[0] == len(rows) - 1):
            return None
        centers.append((rows[0] + rows[-1] + 1) / 2)
    if centers[0] != centers[1]:
        return None
    center = centers[0]
    dot = int(center) * width * 3 + x * 3
    return plane.top + center if min(rgb[dot : dot + 3]) >= 245 else None


def _different(rgb, width):
    row = width * 3
    count = 0
    for i in range(0, len(rgb), row):
        a, b = rgb[i : i + row // 2], rgb[i + row // 2 : i + row]
        if a != b:
            count += sum(a[j : j + 3] != b[j : j + 3] for j in range(0, len(a), 3))
    return count


def _runs(crops, plane=ANDROID):
    """Keep one lossless image per consecutive run of byte-identical crops."""
    runs, previous, size, count = [], None, 0, 0
    for rgb, repeats in crops:
        index = count
        count += repeats
        require(count <= plane.limit, "bounded RGB frame count")
        if rgb == previous:
            runs[-1]["count"] += repeats
            continue
        previous = rgb
        picture = encode_png(plane.width, plane.width, rgb)
        size += len(picture)
        require(size <= _RGB_PACKED, "bounded lossless motion gallery")
        runs.append(
            {
                "first": index,
                "count": repeats,
                "changedPixels": _different(rgb, plane.width),
                "systemY": _center(rgb, plane.width // 4, plane),
                "replayY": _center(rgb, 3 * plane.width // 4, plane),
                "sha256": hashlib.sha256(rgb).hexdigest(),
                "png": base64.b64encode(picture).decode("ascii"),
            }
        )
    return runs


def inspect(path):
    return _runs((crop, 1) for crop in _crops(path))


def archive(recording_id, frames, platform="android"):
    plane = _plane(platform)
    data = {
        "format": plane.format,
        "recordingId": recording_id,
        "region": plane.region,
        "images": [{"count": f["count"], "png": f["png"]} for f in frames],
    }
    if plane is IOS:
        data.update(incomplete=frames[0]["incomplete"], timesMs=[t for f in frames for t in f["timesMs"]])
    return data


def load(path, recording_id, platform="android"):
    """Recompute differences and coverage from the original crops, never a saved verdict."""
    plane = _plane(platform)
    path = path.expanduser()
    limit = _RGB_PACKED * 2
    require(path.is_file() and path.stat().st_size <= limit, "bounded RGB evidence")
    with path.open("rb") as stream:
        content = stream.read(limit + 1)
    require(len(content) <= limit, "bounded RGB evidence")
    data = parse_json(content)
    require(
        type(data) is dict
        and data.get("format") == plane.format
        and data.get("recordingId") == recording_id
        and data.get("region") == plane.region
        and type(data.get("images")) is list
        and 0 < len(data["images"]) <= plane.limit,
        "RGB evidence from the same recording",
    )

    require(
        all(
            type(item) is dict
            and type(item.get("png")) is str
            and type(item.get("count")) is int
            and item["count"] > 0
            for item in data["images"]
        ),
        "RGB image and repeat count",
    )
    count = sum(item["count"] for item in data["images"])
    require(count <= plane.limit, "bounded RGB frame count")
    if plane is IOS:
        times = data.get("timesMs")
        require(
            type(data.get("incomplete")) is bool
            and type(times) is list
            and len(times) == count
            and all(type(t) in (int, float) and 0 <= t <= 60000 for t in times)
            and all(a < b for a, b in zip(times, times[1:])),
            "one increasing watch timestamp per layer sample",
        )

    def unpack():
        for item in data["images"]:
            try:
                png = base64.b64decode(item["png"], validate=True)
                header = struct.pack(">IIBB", plane.width, plane.width, 8, 2)
                require(png[16:26] == header, "native-size RGB PNG")
                _, _, rgb = decode_png(png)
            except ValueError:
                raise Failure("INVALID_ARGUMENT", "Invalid RGB image.") from None
            yield rgb, item["count"]

    frames = _runs(unpack(), plane)
    if plane is IOS:
        frames[0]["incomplete"] = data["incomplete"]
        for f in frames:
            f["timesMs"] = times[f["first"] : f["first"] + f["count"]]
    return frames


def _pixels(row, scale):
    if any(value is None or not math.isfinite(value) for value in row):
        return None
    return tuple(math.floor(v * scale + 0.5) for v in row)


def _path(rows, scale=1):
    # The recorder and the UI clock need not repeat a still equally often.
    # Require the same ordered positions, including both endpoints.
    path = []
    for row in rows:
        pair = _pixels(row, scale)
        if pair is None:
            return []
        if not path or pair != path[-1]:
            path.append(pair)
    return path


def _clock_matches(check, frames):
    # Both iOS observers have the same time origin and round to 0.01 ms.
    # Every refresh during motion must match, with no fitted time offset.
    if frames[0]["incomplete"] or not check["points"]:
        return False
    t0, t1 = check["points"][0][0], check["points"][-1][0]
    observed = [
        (t, _pixels((f["systemY"], f["replayY"]), 1)) for f in frames for t in f["timesMs"] if t0 <= t <= t1
    ]
    expected = [(t, _pixels(pair, IOS.scale)) for t, *pair in check["points"]]
    return observed == expected


def assess(check, frames):
    plane = _plane(check["platform"])
    positions = _path((r["systemY"], r["replayY"]) for r in frames)
    trace = _path((p[1:] for p in check["points"]), plane.scale)
    different = sum(row["count"] for row in frames if row["changedPixels"])
    middle = plane.top + plane.width // 2
    start, end = middle + 80 * plane.scale, middle - 80 * plane.scale
    matched = (
        len(positions) >= 9
        and positions == trace
        and positions[0] == (start, start)
        and positions[-1] == (end, end)
    )
    extra = {}
    if plane is IOS:
        extra = {"method": "CALayer.presentation.render", "clockMatched": _clock_matches(check, frames)}
    complete = matched and check["outcome"] == "passed" and check["sameFrame"] and extra.get("clockMatched", True)
    return {
        "format": "simharbor-motion-rgb/v1",
        "recordingId": check["recordingId"],
        "outcome": "failed" if different else "passed" if complete else "inconclusive",
        "region": plane.region,
        "pixelsPerHalf": plane.width * plane.width // 2,
        "framesCompared": sum(r["count"] for r in frames),
        "framesDifferent": different,
        "maxChangedPixels": max(r["changedPixels"] for r in frames),
        "pathMatched": matched,
        "uniquePositions": len(positions),
        "probeOutcome": check["outcome"],
        **extra,
    }


def attach(check, frames):
    plane = _plane(check["platform"])
    require(
        check["source"] == plane.clock
        and check["channel"] == "y"
        and check["system"] == plane.node
        and check["replica"] == "lab-replay"
        and check["sameFrame"],
        "Motion Lab probes from the corresponding platform and clock",
    )
    report = assess(check, frames)
    check["rgb"] = report
    report["runs"] = [{k: v for k, v in r.items() if k != "png"} for r in frames]
    if report["outcome"] == "failed":
        check["reasons"].append("rgb-difference")
        check["outcome"] = "failed"
    if not report["pathMatched"]:
        check["reasons"].append("rgb-coverage")
    if not report.get("clockMatched", True):
        check["reasons"].append("rgb-clock")
    if report["outcome"] == "inconclusive" and check["outcome"] != "failed":
        check["outcome"] = "inconclusive"
