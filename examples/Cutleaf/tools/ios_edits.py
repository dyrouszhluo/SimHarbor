"""Check an Android movie against a fresh Cutleaf iOS installation and an empty Photos library."""

import math
import shutil
import time

from simharbor import delivery, host, media_check
from simharbor.common import write_json
from simharbor.errors import Failure, require
from simharbor.runtime import binary_digest

from .acceptance import BUNDLE, MOVIE, ios_stamp
from .movie_clock import presentation

TILE = "PXGGridLayout-Info"


def tiles(snapshot):
    return [n for n in snapshot["nodes"] if n["role"] == "Image" and n["id"] == TILE]


def picker(box, original=None):
    """Wait for Photos to index the saved video and for the layout to stop shifting."""
    deadline = time.monotonic() + 30
    previous = None
    while time.monotonic() < deadline:
        snapshot = box.call("ui.tree")
        items = tiles(snapshot)
        labels = {item["label"] for item in items}
        count = 2 if original else 1
        if (
            not snapshot["truncated"]
            and len(items) == len(labels) == count
            and "" not in labels
            and (not original or original in labels)
        ):
            current = [(n["label"], n["frame"]) for n in items]
            if current == previous:
                return snapshot
            previous = current
        else:
            previous = None
        time.sleep(0.4)
    raise Failure(
        "PICKER_UNAVAILABLE",
        "Photos did not show the expected videos. Check indexing and picker accessibility IDs.",
        3,
    )


def timecode(seconds):
    ticks = int(seconds * 100 + 0.5)
    return f"{ticks // 6000:02}:{ticks // 100 % 60:02}.{ticks % 100:02}"


def photo_timeline(media, planned, movie):
    """Resolve the presentation interval for this silent, single-video iOS export."""
    # Photos opens AVAssetTrack.timeRange after applying the MP4 edit list.
    # The format estimate follows the movie in ffprobe 4 or the samples in
    # ffprobe 6. Neither substitutes for the independent movie clock.
    estimate, samples = media["containerDuration"], media["duration"]
    # A partial final sample can be rounded up when re-encoded. It must occupy
    # the same last frame and cannot also claim a trailing edit past the samples.
    fractional = abs(movie - samples) <= 0.001 and math.ceil((movie - 0.001) * 30) == math.ceil(
        (planned - 0.001) * 30
    )
    if not (
        media["audio"] is None
        and abs(media["videoStart"]) <= 0.001
        and (abs(movie - planned) <= 0.001 or fractional)
        and min(abs(estimate - movie), abs(estimate - samples)) <= 0.001
        and -0.001 <= movie - samples <= 1 / 30 + 0.000001
    ):
        raise Failure(
            "MEDIA_MISMATCH",
            "Unexpected presentation or sample duration in the silent iOS export.",
            expected=planned,
            presentationDuration=movie,
            containerDuration=estimate,
            duration=samples,
            exit_code=1,
        )
    return movie


def verify_export(path, report, result, planned, message):
    """A failed edit-list check must not leave a green decoder receipt on disk."""
    if result["passed"]:
        try:
            result["presentationDuration"] = photo_timeline(result["media"], planned, presentation(path))
        except Failure as exc:
            result["passed"] = False
            result["clockError"] = exc.public()
        result["checks"]["presentation"] = result["passed"]
    write_json(report, result)
    if not result["passed"]:
        raise Failure("MEDIA_MISMATCH", message, 1, **result)
    return result["presentationDuration"]


def saved_tile(snapshot, original):
    """The two thumbnails share an ID. Select only the one added after saving, independent of locale."""
    items = tiles(snapshot)
    added = [n for n in items if n["label"] and n["label"] != original]
    originals = sum(n["label"] == original for n in items)
    if not original or snapshot["truncated"] or len(items) != 2 or len(added) != 1 or originals != 1:
        raise Failure("PICKER_AMBIGUOUS", "Expected the original and exactly one new Photos video.", 3)
    left, top, width, height = snapshot["screen"]
    x, y, w, h = added[0]["frame"]
    require(w > 0 and h > 0 and width > 0 and height > 0, "visible picker tile")
    point = {"x": (x + w / 2 - left) / width, "y": (y + h / 2 - top) / height}
    require(all(0 < v < 1 for v in point.values()), "tile centre on screen")
    return point


def exercise(box, movie, folder, duration):
    slowed = duration * 2

    def tap(target):
        box.call("ui.tap", {"target": target})

    def wait(target, label=None):
        args = {"target": target, "timeoutMs": 30000}
        if label:
            args["label"] = label
        return box.call("ui.wait", args)

    def verify_timeline(milliseconds, speed):
        box.call(
            "runtime.wait",
            {
                "where": {"storage.parts": 1, "storage.durationMs": milliseconds, "storage.speedPercent": speed},
                "timeoutMs": 15000,
            },
        )

    def screenshot(name):
        shutil.copyfile(box.call("screenshot")["path"], folder / (name + ".png"))

    def settle():
        box.call("ui.settle", {"stableMs": 500, "timeoutMs": 10000})

    def export(destination, count):
        previous = ios_stamp(box)
        if count > 1 and previous is None:
            raise Failure("EXPORT_CHANGED", "The previous export disappeared before re-encoding.", 1)
        tap("edit.export")
        wait("export.done")
        box.call("runtime.wait", {"where": {"storage.exports": count}})
        current = ios_stamp(box)
        if not current or current == previous:
            raise Failure("STALE_MOVIE", "The iOS export produced no new movie.", 1)
        result = delivery.pull(box, MOVIE, destination)
        if ios_stamp(box) != current:
            raise Failure("DOCUMENT_CHANGED", "The iOS export changed while it was being pulled.", 1)
        return result

    require(box.state()["installed"]["bundleId"] == BUNDLE, "Cutleaf iOS app")
    granted = box.call("device.privacy", {"action": "grant", "service": "photos-add"})
    require(granted["appState"] == "stopped", "grant before launch")
    host.media(box, [movie])
    box.call("app.launch")
    wait("time.duration", "00:08.00")
    tap("media.import")
    original = tiles(picker(box))[0]["label"]
    screenshot("original")
    tap(TILE)
    wait("time.duration", timecode(duration))
    verify_timeline(int(duration * 1000 + 0.5), 100)
    screenshot("imported")
    for button in ("tool.crop", "crop.feed", "tool.speed", "speed.0.5x"):
        tap(button)
    wait("time.duration", timecode(slowed))
    verify_timeline(int(slowed * 1000 + 0.5), 50)
    screenshot("edit")
    rendered = folder / "roundtrip.mp4"
    info = export(rendered, 1)
    checks = media_check.check(
        rendered, duration=slowed, ratio="4:5", color=True, motion=True, silent=True, reference=movie, speed=0.5
    )
    saved_duration = verify_export(
        rendered, folder / "decoded.json", checks, slowed, "The iOS re-edit did not match the Android movie."
    )
    sample_duration = checks["media"]["duration"]

    tap("export.save")
    wait("export.save", "Saved")
    screenshot("saved")
    tap("export.done")
    wait("time.duration", timecode(slowed))
    settle()
    tap("edit.export")
    wait("export.cancel")
    tap("export.cancel")
    wait("edit.export")
    settle()
    box.call("runtime.wait", {"where": {"storage.exports": 1}})
    after = delivery.pull(box, MOVIE, folder / "after-cancel.mp4")
    if after["sha256"] != info["sha256"]:
        raise Failure("EXPORT_CHANGED", "Cancellation changed the previous export.", 1)

    tap("media.import")
    picker(box, original)
    screenshot("library")
    box.call("ui.point", saved_tile(box.call("ui.tree"), original))
    # The button can enter the tree before the system dialog finishes animating.
    box.call("ui.wait", {"label": "Replace video", "timeoutMs": 15000})
    settle()
    box.call("ui.check", {"label": "Replace video"})
    box.call("ui.tap", {"label": "Replace video"})
    box.call("ui.wait", {"label": "Replace video", "gone": True, "timeoutMs": 10000})
    saved_ms = int(saved_duration * 1000 + 0.5)
    wait("time.duration", timecode(saved_duration))
    verify_timeline(saved_ms, 100)
    screenshot("reimported")
    final = delivery.pull(box, MOVIE, folder / "after-import.mp4")
    if final["sha256"] != info["sha256"]:
        raise Failure("EXPORT_CHANGED", "Reimporting changed the previous export.", 1)
    # Re-encode the project loaded from Photos. The private document above only
    # proves that the prior export survived, not which movie the picker opened.
    file = folder / "reimported.mp4"
    readback = export(file, 2)
    # Cutleaf renders at 30 fps. Only a partial final frame needs room to round
    # to a frame boundary. Use the timeline's millisecond precision to tell.
    whole_frames = abs(sample_duration - round(sample_duration * 30) / 30) < 0.001
    match = media_check.check(
        file,
        duration=sample_duration,
        container_duration=checks["media"]["containerDuration"],
        tolerance=0.01 if whole_frames else 1 / 30,
        ratio="4:5",
        color=True,
        motion=True,
        silent=True,
        reference=rendered,
        speed=1,
    )
    readback_duration = verify_export(
        file,
        folder / "reimported.json",
        match,
        saved_duration,
        "The video read back from Photos differs from the original export.",
    )
    return {
        "passed": True,
        "device": box.state()["device"],
        "ios": box.state()["runtime"],
        "inputSHA256": binary_digest(movie),
        "outputSHA256": info["sha256"],
        "presentationDuration": saved_duration,
        "checks": checks["checks"],
        "media": checks["media"],
        "grantBeforeLaunch": granted["appState"],
        "cancelPreserved": True,
        "savedToPhotos": True,
        "reimport": {
            "durationMs": saved_ms,
            "presentationDuration": readback_duration,
            "speedPercent": 100,
            "parts": 1,
            "sha256": readback["sha256"],
            "checks": match["checks"],
            "media": match["media"],
        },
    }
