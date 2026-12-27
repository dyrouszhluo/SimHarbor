"""Build a deterministic, explicitly synthetic recording for hosted CI without device credentials."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from simharbor import media_check, motion_compare
from tests.test_motion_baseline import DESIGN, trio


def main(folder):
    folder.mkdir(parents=True, exist_ok=False)
    traces = trio()
    report = motion_compare.compare_traces(traces, baseline="sheet")
    report["synthetic"] = True
    (folder / "comparison.json").write_text(json.dumps(report))
    rows = traces["ios"]["samples"]
    rgb = bytes.fromhex(DESIGN["background"][1:])
    fill = bytes.fromhex(DESIGN["primary"][1:])
    frames = bytearray()
    for row in rows:
        v = row["value"]
        frame = bytearray(rgb * (400 * 800))
        x = round(v["x"] - v["w"] / 2)
        y = round(v["y"] - v["h"] / 2)
        for top in range(y, y + v["h"]):
            start = (top * 400 + x) * 3
            frame[start : start + 3 * v["w"]] = fill * v["w"]
        frames.extend(frame)
    video = folder / "ios.mp4"
    subprocess.run(
        [
            media_check.tool("ffmpeg"),
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-s",
            "400x800",
            "-pix_fmt",
            "rgb24",
            "-r",
            "25",
            "-i",
            "pipe:0",
            "-threads",
            "1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            video,
        ],
        input=frames,
        check=True,
    )
    clip = video.read_bytes()
    for key, trace in traces.items():
        if key != "ios":
            (folder / f"{key}.mp4").write_bytes(clip)
        movie = {
            "platform": key,
            "recordingId": trace["recordingId"],
            "ptsMs": [i * 40 for i in range(len(rows))],
            "durationMs": len(rows) * 40,
            "offsetMs": 0,
            "uncertaintyMs": 0,
            "width": 400,
            "height": 800,
            "sha256": hashlib.sha256(clip).hexdigest(),
        }
        (folder / f"{key}.json").write_text(json.dumps({"trace": trace, "movie": movie}))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
