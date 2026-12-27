"""Bounded, presentation-time-aligned comparison of every stock Cutleaf frame."""

from array import array
from dataclasses import dataclass

from . import media_check
from .common import parse_json, run
from .errors import Failure

# Also allow comparing historical 60 Hz exports (225 frames) to the 30 Hz target.
LIMIT = 240
FPS = 30
COUNT = 113


@dataclass
class Track:
    pts_us: list
    luma: list
    rgb: tuple = ()

    def summary(self):
        skew = max(abs(t - round(i * 1_000_000 / FPS)) for i, t in enumerate(self.pts_us))
        return {"count": len(self.pts_us), "ptsUs": self.pts_us, "maxGridDeltaMs": skew / 1000}


def _timestamps(path):
    raw = run(
        [
            media_check.tool("ffprobe"),
            "-v",
            "error",
            "-threads",
            "1",
            "-select_streams",
            "v:0",
            "-read_intervals",
            f"%+#{LIMIT + 1}",
            "-show_frames",
            "-show_entries",
            "frame=pts_time,pkt_pts_time",
            "-of",
            "json",
            *media_check.local_input(path),
        ],
        timeout=60,
    )
    try:
        frames = parse_json(raw)["frames"]
        if type(frames) is not list or not 0 < len(frames) <= LIMIT:
            raise ValueError
        pts = []
        for frame in frames:
            # ffprobe 4.x names the presentation timestamp pkt_pts_time.
            value = frame["pts_time"] if "pts_time" in frame else frame["pkt_pts_time"]
            if not isinstance(value, str) or not -0.001 <= float(value) < 4:
                raise ValueError
            stamp = round(float(value) * 1_000_000)
            if pts and stamp <= pts[-1]:
                raise ValueError
            pts.append(stamp)
        return pts
    except (Failure, ValueError, TypeError, KeyError, OverflowError):
        raise Failure("MEDIA_MISMATCH", "Invalid Cutleaf presentation timestamps or frame count.", 1) from None


def read(path, *, color=False):
    pts = _timestamps(path)
    side = media_check.SIDE
    raw = media_check.decode(
        path,
        "-map",
        "0:v:0",
        "-an",
        "-filter_threads",
        "1",
        "-vf",
        f"scale={side}:{side}:flags=area",
        "-frames:v",
        str(LIMIT + 1),
        "-vsync",
        "0",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
    )
    size = media_check.PIXELS * 3
    if len(raw) != len(pts) * size:
        raise Failure("MEDIA_MISMATCH", "Cutleaf decoded frames disagree with the timestamp count.", 1)
    images = tuple(raw[i : i + size] for i in range(0, len(raw), size))
    return Track(pts, [array("f", media_check.luma(rgb)) for rgb in images], images if color else ())


def rgb_mae(x, y):
    if not x or len(x) != len(y) or len(x) % 3:
        raise Failure("MEDIA_MISMATCH", "Expected two complete RGB samples of the same size.", 1)
    return [round(sum(abs(u - v) for u, v in zip(x[c::3], y[c::3])) / (len(x) // 3), 6) for c in range(3)]


def amber_reference(rgb):
    """Coast Amber +10/-10/+20, derived from source samples without any app code."""
    # Decode before tinting. The renderer transforms at full resolution, so
    # this check on 64x64 samples tests the overall grade, not pixel identity.
    linear = [(n / 255) ** (1 / 0.51) for n in range(256)]
    result = bytearray()
    for r, g, b in zip(rgb[::3], rgb[1::3], rgb[2::3]):
        channels = (linear[r], linear[g], linear[b])
        gray = 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]
        for v, gain in zip(channels, (1.3, 1, 0.7)):
            light = 0.92 * gain * (0.66 * v + 0.34 * gray) + 0.0576
            # All values exceed the sRGB toe because of the positive bias.
            result.append(round(255 * (1.055 * min(light, 1) ** (1 / 2.4) - 0.055)))
    return result


def _nearest(times, t):
    return min(range(len(times)), key=lambda i: abs(times[i] - t))


def compare(left, right):
    a, b = left.pts_us, right.pts_us
    if (left.rgb or right.rgb) and (len(left.rgb) != len(a) or len(right.rgb) != len(b)):
        raise Failure("MEDIA_MISMATCH", "Color comparison requires every frame on both sides.", 1)
    # Include both directions so a dropped frame or unmatched tail cannot disappear.
    indices = {(i, _nearest(b, t)) for i, t in enumerate(a)}
    indices.update((_nearest(a, t), j) for j, t in enumerate(b))
    rows = []
    for i, j in sorted(indices):
        x, y = left.luma[i], right.luma[j]
        error = sum(abs(u - v) for u, v in zip(x, y)) / len(x)
        rows.append(
            {
                "left": i,
                "right": j,
                "lumaMae": round(error, 6),
                "lumaCorrelation": media_check.correlation(x, y, digits=6),
            }
        )
        if left.rgb:
            rows[-1]["rgbMae"] = rgb_mae(left.rgb[i], right.rgb[j])
    peak = max(rows, key=lambda r: r["lumaMae"])
    color = {}
    if left.rgb:
        channel_peak = max(rows, key=lambda r: max(r["rgbMae"]))
        color = {
            "meanRgbMae": [round(sum(c) / len(c), 4) for c in zip(*(r["rgbMae"] for r in rows))],
            "peakRgbMae": max(channel_peak["rgbMae"]),
            "peakRgbIndex": rows.index(channel_peak),
        }
    return {
        **color,
        "compared": len(rows),
        "maxPtsDeltaMs": max(abs(a[i] - b[j]) for i, j in indices) / 1000,
        "meanLumaMae": round(sum(row["lumaMae"] for row in rows) / len(rows), 4),
        "peakLumaMae": peak["lumaMae"],
        "minLumaCorrelation": min(row["lumaCorrelation"] for row in rows),
        "peakIndex": rows.index(peak),
        "rows": rows,
    }
