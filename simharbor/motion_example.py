"""Read the published lab observations. No mobile host or simulator is contacted."""

import hashlib
import shutil
from pathlib import Path

from . import motion_compare, motion_video
from .common import parse_json
from .errors import Failure, require

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/MotionLab/traces"


class Example:
    files = {"reference": "system", "system-repeat": "repeat", "linear": "linear", "replay-1": "replay"}

    def __init__(self, platform, *, calibrated=False):
        require(platform in motion_compare.PLATFORMS, "example platform")
        self.platform = platform
        self.root = EXAMPLES / platform
        self.calibrated = calibrated
        if calibrated:
            require(platform in {"ios", "android"}, "lossless example platform")
            self.root /= "calibrated"
        self.manifest = parse_json((self.root / "measurements.json").read_bytes())
        require(self.manifest.get("platform") == platform, "sample measurement platform")
        self.node = self.trace("reference")["node"]
        self.screen_method = self.manifest["method"]

    def trace(self, label, attempt=1):
        name = f"{label}-{attempt}" if self.calibrated else self.files[label]
        return motion_compare._read(self.root / (name + ".json"), self.platform)

    def probe(self, name):
        from . import motion_rgb

        require(self.calibrated, "calibrated observations")
        traces = [
            motion_compare._read(self.root / f"{name}-{side}.json", self.platform)
            for side in ("system", "replay")
        ]
        frames = motion_rgb.load(self.root / f"{name}-rgb.json", traces[0]["recordingId"], self.platform)
        return traces, frames

    def verify_series(self, out, result):
        """Compare the ordered captures, including every inconclusive attempt.

        Only use names constructed by the runner. The manifest never selects
        files, the playback table, the stopping rule or a measurement limit.
        """
        require(self.calibrated, "calibrated observations")
        for section, suffixes in (("runs", ("",)), ("probeAttempts", ("-system", "-replay", "-rgb"))):
            observed = []
            for trial in result[section]:
                item = {k: trial[k] for k in ("name", "outcome", "recordingId")}
                item["sha256"] = [
                    hashlib.sha256((out / (trial["name"] + suffix + ".json")).read_bytes()).hexdigest()
                    for suffix in suffixes
                ]
                observed.append(item)
            if observed != self.manifest.get(section):
                raise Failure("SAMPLE_CHANGED", "The measured inputs or their verdicts changed.", 3)

    def matches(self, digest):
        return self.manifest["playbackSha256"] == digest

    def paired(self, out, max_px=None, *, exact_pixels=False, same_frame=False):
        from . import motion_paired

        path = self.root / "paired.mp4"
        require(
            not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= motion_video.MAX_BYTES,
            "sample recording",
        )
        video = out / "screen-paired.mp4"
        shutil.copyfile(path, video)
        if hashlib.sha256(video.read_bytes()).hexdigest() != self.manifest["videoSha256"]:
            raise Failure("SAMPLE_CHANGED", "The example recording differs from the measured file.", 3)
        result = motion_paired.inspect(
            video, self.platform, self.screen_method, max_px, exact_pixels=exact_pixels, same_frame=same_frame
        )
        return {"recordingId": self.manifest["pairedRecordingId"], **result}
