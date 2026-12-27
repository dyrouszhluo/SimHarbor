"""Collect an opt-in ArkUI component burst from our own disposable debug application."""

import math
import re
import tempfile
from pathlib import Path

from . import harmony_watch, media_check, motion_video
from .common import home, parse_json, run
from .errors import Failure, require

METHOD = "ArkUI ComponentSnapshot"
REQUEST = "SimHarborFrames.request"
MAX_BYTES = 60 * 1024 * 1024


def validate(data, token):
    if (
        type(data) is dict
        and data.get("id") == token
        and data.get("error") in ("order", "snapshot", "geometry", "capacity")
    ):
        raise Failure(
            "COMPONENT_REJECTED",
            "The debug app rejected this burst.",
            3,
            reason=data["error"],
            recordingId=token,
        )
    require(
        type(data) is dict
        and data.get("id") == token
        and re.fullmatch("[a-f0-9]{32}", token)
        and data.get("error") == "",
        "completed component capture",
    )
    w, h = data.get("width"), data.get("height")
    require(
        type(w) is type(h) is int and 160 <= h <= w <= 1024 and data.get("format") in ("rgba", "bgra"),
        "component pixel format",
    )
    times = data.get("times")
    latency = data.get("latency")
    skipped = data.get("skipped")
    require(
        type(times) is type(latency) is list
        and 2 <= len(times) == len(latency) <= 120
        and type(skipped) is int
        and 0 <= skipped <= 1000,
        "component sample count",
    )
    require(
        all(type(n) in (int, float) and 0 <= n < 5000 and math.isfinite(n) for n in times + latency)
        and times[0] == 0
        and all(a < b and a + u <= b + v + 1e-6 for a, b, u, v in zip(times, times[1:], latency, latency[1:]))
        and all(a + delay <= b + 1e-6 for a, b, delay in zip(times, times[2:], latency)),
        "ordered snapshots with no more than two outstanding",
    )
    expected = w * h * 4 * len(times)
    require(expected <= MAX_BYTES, "bounded component frames")
    return expected


def encode_movie(data, raw, path):
    """Assign each actual frame its request time. No interpolation or fixed-rate retiming."""
    w, h = data["width"], data["height"]
    pts = [round(t * 1000) for t in data["times"]]
    require(all(a < b for a, b in zip(pts, pts[1:])), "strictly increasing component timestamps")
    timeline = "+".join(f"eq(N\\,{i})*{us}" for i, us in enumerate(pts))
    # The lab node fills the width and is shorter than a square. Add plain
    # margins outside its top and bottom so the normal detector sees all pixels.
    side = w + w % 2
    vf = f"pad={side}:{side}:0:(oh-ih)/2:color=0xf2f6fc,settb=1/1000000,setpts={timeline}"
    run(
        [
            media_check.tool("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-protocol_whitelist",
            "file",
            "-f",
            "rawvideo",
            "-pixel_format",
            data["format"],
            "-video_size",
            f"{w}x{h}",
            "-framerate",
            "60",
            "-i",
            raw,
            "-vf",
            vf,
            "-vsync",
            "0",
            "-enc_time_base",
            "1:1000000",
            "-threads",
            "2",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "15",
            "-video_track_timescale",
            "1000000",
            "-movflags",
            "+faststart",
            "-n",
            path,
        ],
        timeout=40,
    )
    info = motion_video.index_movie(path)
    require([round(t * 1000) for t in info["ptsMs"]] == pts, "one component frame per original timestamp")
    return {
        "method": METHOD,
        "frames": len(pts),
        "width": w,
        "height": h,
        "skippedWhileBusy": data["skipped"],
        "requestMs": data["times"],
        "latencyMs": data["latency"],
        "maxLatencyMs": max(data["latency"]),
    }


def request(app, token):
    require(
        app.managed
        and app.bundle == "dev.simharbor.motionlab"
        and type(token) is str
        and re.fullmatch("[a-f0-9]{32}", token),
        "disposable Motion Lab recording",
    )
    probe = harmony_watch.HarmonyProbe(app)
    require(not probe.exists(REQUEST, 32), "unused component capture request")
    with tempfile.TemporaryDirectory(dir=home()) as folder:
        file = Path(folder) / "id"
        file.write_text(token, encoding="ascii")
        probe.send(REQUEST, file)
    return probe


def retrieve(probe, token, path):
    """The host uses fixed filenames bound to this recording, never paths from the app."""
    prefix = "SimHarborFrames-" + token
    if not probe.exists(prefix + ".json", 16384):
        raise Failure("COMPONENT_NOT_READY", "No completed component recording.", 3)
    data = parse_json(probe.shell("head", "-c", "16385", harmony_watch.BASE + prefix + ".json").encode())
    expected = validate(data, token)
    name = prefix + ".bin"
    require(probe.exists(name, expected), "component pixels")
    with tempfile.TemporaryDirectory(dir=home()) as folder:
        raw = Path(folder) / "component.raw"
        device = probe.device
        device._foreground()
        text = device._command("file", "recv", "-b", device.bundle, harmony_watch.BASE + name, raw, timeout=45)
        require(
            "FileTransfer finish" in text
            and not raw.is_symlink()
            and raw.is_file()
            and raw.stat().st_size == expected,
            "complete component pixel data",
        )
        return encode_movie(data, raw, path)


def clean(probe, token):
    prefix = "SimHarborFrames-" + token
    probe.remove(REQUEST, prefix + ".json", prefix + ".bin")


def assess(check, timing):
    """The pixel difference is simultaneous even when individual capture requests incur latency."""
    times = [round(t * 1000) / 1000 for t in timing["requestMs"]]
    if check["points"]:
        first = times.index(check["points"][0][0])
        last = times.index(check["points"][-1][0])
        selection = slice(max(0, first - 1), last + 1)
        delays = timing["latencyMs"][selection]
        ends = [a + b for a, b in zip(times[selection], delays)]
        timing.update(
            motionMaxLatencyMs=max(delays),
            maxCompletionGapMs=max((b - a for a, b in zip(ends, ends[1:])), default=0),
        )
        if max(timing["motionMaxLatencyMs"], timing["maxCompletionGapMs"]) > check["limits"]["maxGapMs"]:
            check["reasons"].append("Component requests or completions exceeded the timing budget.")
            if check.get("centerOutcome") == "passed":
                check["centerOutcome"] = "inconclusive"
            if check["outcome"] != "failed":
                check["outcome"] = "inconclusive"
    check["component"] = timing
