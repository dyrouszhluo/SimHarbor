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


def read(path):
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
    return Track(pts, [array("f", media_check.luma(raw[i : i + size])) for i in range(0, len(raw), size)])


def _nearest(times, t):
    return min(range(len(times)), key=lambda i: abs(times[i] - t))


def compare(left, right):
    a, b = left.pts_us, right.pts_us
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
    peak = max(rows, key=lambda r: r["lumaMae"])
    return {
        "compared": len(rows),
        "maxPtsDeltaMs": max(abs(a[i] - b[j]) for i, j in indices) / 1000,
        "meanLumaMae": round(sum(row["lumaMae"] for row in rows) / len(rows), 4),
        "peakLumaMae": peak["lumaMae"],
        "minLumaCorrelation": min(row["lumaCorrelation"] for row in rows),
        "peakIndex": rows.index(peak),
        "rows": rows,
    }
