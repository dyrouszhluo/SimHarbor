"""Write a local, portable viewer for a verified Cutleaf run. No server, SDK or network."""

import json
import re
from pathlib import Path
from urllib.parse import quote

from simharbor.common import atomic
from simharbor.errors import require


def _mean_fps(platform):
    # ffprobe reports avg_frame_rate as a rational, including the partial last frame.
    value = platform.get("media", {}).get("frameRate")
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}/[0-9]{1,10}", value):
        frames, seconds = map(int, value.split("/"))
        if seconds and frames:
            return frames / seconds
    return None


def render(root, result, *, bundle=False):
    root = Path(root).resolve()
    require(result["phase"] == "verified" and result["cleanup"]["removed"], "completed cross-check")
    paired = result["paired"]
    sources = paired["platforms"]
    require(set(sources) == {"ios", "android"} and paired["phase"] == "verified", "both platforms")
    directory = Path(paired["evidence"])

    def movie(path, name):
        file = (root / name if bundle else root / path).resolve(strict=True)
        require(file.is_relative_to(root) and file.suffix == ".mp4" and file.is_file(), "movie in report")
        return quote(file.relative_to(root).as_posix())

    media = {
        "source": movie("append/coast.mp4", "Coast.mp4"),
        "ios": movie(directory / "ios/Cutleaf.mp4", "Cutleaf-iOS.mp4"),
        "android": movie(directory / "android/Cutleaf.mp4", "Cutleaf-Android.mp4"),
        "portrait": movie("append/portrait.mp4", "Cutleaf-Portrait.mp4"),
        "onAndroid": movie("ios-to-android/roundtrip.mp4", "Cutleaf-iOS-to-Android.mp4"),
        "onIOS": movie("android-to-ios/roundtrip.mp4", "Cutleaf-Android-to-iOS.mp4"),
        "readback": movie("android-to-ios/reimported.mp4", "Cutleaf-Photos-Readback.mp4"),
    }
    if bundle:
        media["walkthrough"] = movie(None, "Cutleaf-Walkthrough.mp4")
    data = {
        "media": media,
        "averageFps": {k: _mean_fps(p) for k, p in sources.items()},
        "profile": "Bazel" if result.get("iosBuild", {}).get("kind") == "bazel" else "Xcode",
        "tests": sum(p.get("tests", 0) for p in sources.values()),
        "assertions": sum(p["assertions"] for p in sources.values()),
        "checks": sum(len(p["checks"]) for p in sources.values()),
        "evidence": "measurements.json" if bundle else "cross-check.json",
    }
    return _page(root, data)


def render_workspace(root, result, name):
    """The workspace has a paired export only. Never imply a re-edit or native test was run."""
    sources = result["platforms"]
    media = {"ios": "ios.mp4", "android": "android.mp4"}
    if (root / "Coast.mp4").is_file():
        media["source"] = "Coast.mp4"
    return _page(
        root,
        {
            "workspace": name,
            "revision": result["revision"],
            "profile": {"xcode": "Xcode", "bazel": "Bazel"}.get(result.get("profile"), "iOS"),
            "media": media,
            "inspections": sum(len(entry["touchrig"].get("inspection", {})) for entry in sources.values()),
            "assertions": sum(p["assertions"] for p in sources.values()),
            "checks": sum(len(p["checks"]) for p in sources.values()),
            "evidence": "acceptance.json",
        },
    )


def _page(root, data):
    payload = json.dumps(data, ensure_ascii=True).replace("<", "\\u003c")
    page = Path(__file__).with_name("showcase.html").read_text(encoding="utf-8")
    require(page.count("__CUTLEAF__") == 1, "Cutleaf viewer template")
    target = root / "index.html"
    atomic(target, page.replace("__CUTLEAF__", payload).encode("utf-8"), exclusive=True)
    return target
