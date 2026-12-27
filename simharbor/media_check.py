"""Decode a local MP4 to test timing, crop, motion, colour and audio independently of the app."""

import array
import math
import os
import re
import shutil
import sys
from pathlib import Path

from . import mobile_tools
from .common import parse_json, run
from .errors import Failure, require

SAMPLES = 11
SIDE = 64
PIXELS = SIDE * SIDE
AUDIO_RATE = 8000


def tool(name):
    explicit = os.environ.get(name.upper()) or shutil.which(name)
    if explicit:
        return explicit
    bundled = (
        mobile_tools.directory() / "media/node_modules" / ("@" + name + "-installer") / "darwin-arm64" / name
    )
    return str(bundled) if os.access(bundled, os.X_OK) else name


def available():
    return all(shutil.which(tool(name)) for name in ("ffmpeg", "ffprobe"))


def ratio_pair(value):
    require(type(value) is str and re.fullmatch(r"[1-9]\d{0,3}:[1-9]\d{0,3}", value), "ratio, e.g. 1:1")
    return tuple(map(int, value.split(":")))


def local_input(file):
    path = Path(file).expanduser().resolve(strict=True)
    require(path.is_file() and 0 < path.stat().st_size <= 1024**3, "local movie up to 1 GiB")
    # Restrict demuxing to local ISO media. No URL, playlist or external reference input.
    return ["-protocol_whitelist", "file", "-f", "mov", "-i", path]


def probe(file):
    # Older ffprobe reports rotate tags, newer ones expose only the display matrix.
    fields = "stream:format=duration"
    text = run(
        [
            tool("ffprobe"),
            "-v",
            "error",
            "-show_entries",
            fields,
            "-of",
            "json",
            *local_input(file),
        ],
        timeout=60,
    )
    data = parse_json(text)
    tracks = data.get("streams", [])
    video = next((track for track in tracks if track.get("codec_type") == "video"), None)
    audio = next((track for track in tracks if track.get("codec_type") == "audio"), None)
    if not video:
        raise Failure("NO_VIDEO", "No decodable video track.", 1)
    try:
        duration = float(video.get("duration", 0))
        width, height = int(video["width"]), int(video["height"])
        rotation = int(
            next(
                (entry["rotation"] for entry in video.get("side_data_list", []) if "rotation" in entry),
                video.get("tags", {}).get("rotate", 0),
            )
        )
        require(rotation % 90 == 0, "right-angle rotation")
        if rotation % 180:
            width, height = height, width
        total = float(data["format"]["duration"])
        video_start = float(video.get("start_time", 0))
        audio_start = float(audio.get("start_time", 0)) if audio else 0
        audio_duration = float(audio.get("duration", 0)) if audio else 0
    except (KeyError, TypeError, ValueError):
        raise Failure("INVALID_MEDIA", "Missing or malformed track metadata.", 1) from None
    require(
        0 < duration <= 600
        and 0 < total <= 600
        and 0 < width <= 8192
        and 0 < height <= 8192
        and all(math.isfinite(n) for n in (video_start, audio_start, audio_duration)),
        "video dimensions or timing",
    )
    return {
        "rotation": rotation,
        "width": width,
        "height": height,
        "duration": duration,
        "containerDuration": total,
        "video": video.get("codec_name"),
        "frames": video.get("nb_frames"),
        "frameRate": video.get("avg_frame_rate"),
        "videoStart": video_start,
        "audio": audio.get("codec_name") if audio else None,
        "audioDuration": audio_duration,
        "audioStart": audio_start,
    }


def decode(file, *options):
    return run(
        [
            tool("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-threads",
            "2",
            *local_input(file),
            *options,
            "-threads",
            "1",
            "pipe:1",
        ],
        timeout=150,
        binary=True,
    )


def frames(file, duration, *, crop=None, start=0):
    # Both sides use identical sampling at the centres of equal-duration bins.
    filters = [
        f"trim=start={start:.9f}:duration={duration:.9f}",
        "setpts=PTS-STARTPTS",
        f"fps={SAMPLES}/{duration:.9f}:round=near",
    ]
    if crop:
        w, h = crop
        filters.append(f"crop=w='trunc(min(iw,ih*{w}/{h})/2)*2':h='trunc(min(ih,iw*{h}/{w})/2)*2'")
    filters.append(f"scale={SIDE}:{SIDE}:flags=area")
    data = decode(
        file,
        "-map",
        "0:v:0",
        "-an",
        "-vf",
        ",".join(filters),
        "-frames:v",
        str(SAMPLES),
        "-vsync",
        "0",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
    )
    if len(data) != 3 * SAMPLES * PIXELS:
        raise Failure("SHORT_VIDEO", "The expected frames could not all be decoded.", 1)
    return data


def luma(rgb):
    return [(r * 54 + g * 183 + b * 19) / 256 for r, g, b in zip(rgb[0::3], rgb[1::3], rgb[2::3])]


def changes(values):
    return [b - a for a, b in zip(values, values[PIXELS:])]


def correlation(xs, ys, *, digits=4):
    xm, ym = sum(xs) / len(xs), sum(ys) / len(ys)
    x = [v - xm for v in xs]
    y = [v - ym for v in ys]
    denom = math.sqrt(sum(v * v for v in x) * sum(v * v for v in y))
    return round(sum(a * b for a, b in zip(x, y)) / denom, digits) if denom else 0


def visual_metrics(data):
    y = luma(data)
    chroma = [max(r, g, b) - min(r, g, b) for r, g, b in zip(data[::3], data[1::3], data[2::3])]
    spread = [max(y[i : i + PIXELS]) - min(y[i : i + PIXELS]) for i in range(0, len(y), PIXELS)]
    diff = changes(y)
    return {
        "samples": SAMPLES,
        "meanChroma": round(sum(chroma) / len(chroma), 3),
        "minLumaRange": round(min(spread), 2),
        "meanFrameChange": round(sum(abs(v) for v in diff) / len(diff), 3),
        "meanLuma": round(sum(y) / len(y), 2),
    }


def sound(file, duration):
    pcm = decode(
        file,
        "-map",
        "0:a:0",
        "-vn",
        "-t",
        str(duration + 0.35),
        "-ac",
        "1",
        "-ar",
        str(AUDIO_RATE),
        "-f",
        "s16le",
    )
    samples = array.array("h", pcm)
    if sys.byteorder == "big":
        samples.byteswap()
    rms = math.sqrt(sum(v * v for v in samples) / max(len(samples), 1))
    return {"audioRms": round(rms, 2), "decodedAudioDuration": round(len(samples) / AUDIO_RATE, 4)}


def check(
    file,
    *,
    duration=None,
    container_duration=None,
    ratio=None,
    mono=False,
    color=False,
    silent=False,
    audio=False,
    motion=False,
    reference=None,
    speed=1,
    start=0,
    tolerance=0.1,
):
    require(not (audio and silent) and not (mono and color), "non-conflicting media expectations")
    require(duration is None or 0.1 <= duration <= 600, "duration")
    require(
        container_duration is None or (duration is not None and 0.1 <= container_duration <= 600),
        "container duration with expected video duration",
    )
    require(0.01 <= tolerance <= 1 and 0.05 <= speed <= 16 and 0 <= start <= 600, "timing")
    require(reference or speed == 1 and start == 0, "reference for speed or start")
    pair = ratio_pair(ratio) if ratio else None
    info = probe(file)
    measured = info["duration"]
    rgb = frames(file, measured)
    info.update(visual_metrics(rgb))
    checks = {"h264": info["video"] == "h264", "visible": info["minLumaRange"] >= 12}
    if duration is not None:
        # An edit list can extend the presentation beyond the encoded samples.
        # Keep the video and movie checks separate when both expectations are known.
        movie = duration if container_duration is None else container_duration
        checks["duration"] = (
            abs(measured - duration) <= tolerance and abs(info["containerDuration"] - movie) <= tolerance
        )
    if pair:
        checks["ratio"] = abs(info["width"] - info["height"] * pair[0] / pair[1]) <= 1
    if mono:
        checks["monochrome"] = info["meanChroma"] <= 4
    if color:
        checks["color"] = info["meanChroma"] >= 8
    if silent:
        checks["silent"] = info["audio"] is None
    if motion:
        checks["motion"] = info["meanFrameChange"] >= 0.25
    if audio:
        checks["aac"] = info["audio"] == "aac"
        if info["audio"]:
            info.update(sound(file, measured))
            checks["audible"] = info["audioRms"] > 12
            checks["sync"] = (
                abs(info["audioStart"] - info["videoStart"]) <= tolerance
                and abs(measured - info["audioDuration"]) <= tolerance
                and abs(measured - info["decodedAudioDuration"]) <= tolerance
            )
    if reference:
        expected = (duration or measured) * speed
        source = probe(reference)
        require(start + expected <= source["duration"] + tolerance, "reference interval")
        ref = frames(reference, expected, crop=pair, start=start)
        actual_y, expected_y = luma(rgb), luma(ref)
        info["spatialCorrelation"] = correlation(actual_y, expected_y)
        info["temporalCorrelation"] = correlation(changes(actual_y), changes(expected_y))
        checks["composition"] = info["spatialCorrelation"] >= 0.94
        if motion:
            checks["motionTiming"] = info["temporalCorrelation"] >= 0.50
    return {"passed": all(checks.values()), "checks": checks, "media": info}
