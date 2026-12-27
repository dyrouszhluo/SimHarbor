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

    def __init__(self, platform):
        require(platform in motion_compare.PLATFORMS, "example platform")
        self.platform = platform
        self.root = EXAMPLES / platform
        self.manifest = parse_json((self.root / "measurements.json").read_bytes())
        require(self.manifest.get("platform") == platform, "sample measurement platform")
        self.node = self.trace("reference")["node"]
        self.screen_method = self.manifest["method"]

    def trace(self, label):
        return motion_compare._read(self.root / (self.files[label] + ".json"), self.platform)

    def matches(self, digest):
        return self.manifest["playbackSha256"] == digest

    def paired(self, out, max_px=None):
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
        result = motion_paired.inspect(video, self.platform, self.screen_method, max_px)
        return {"recordingId": self.manifest["pairedRecordingId"], **result}
