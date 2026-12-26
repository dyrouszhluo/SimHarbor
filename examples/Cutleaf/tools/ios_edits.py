"""Check an Android movie against a fresh Cutleaf iOS installation and an empty Photos library."""

import shutil
import time

from simharbor import delivery, host, media_check
from simharbor.common import write_json
from simharbor.errors import Failure, require
from simharbor.runtime import binary_digest

from .acceptance import BUNDLE, MOVIE, ios_stamp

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
    write_json(folder / "decoded.json", checks)
    if not checks["passed"]:
        raise Failure("MEDIA_MISMATCH", "The iOS re-edit did not match the Android movie.", 1, **checks)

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
    saved_duration = checks["media"]["duration"]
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
    whole_frames = abs(saved_duration - round(saved_duration * 30) / 30) < 0.001
    match = media_check.check(
        file,
        duration=saved_duration,
        tolerance=0.01 if whole_frames else 1 / 30,
        ratio="4:5",
        color=True,
        motion=True,
        silent=True,
        reference=rendered,
        speed=1,
    )
    write_json(folder / "reimported.json", match)
    if not match["passed"]:
        raise Failure(
            "MEDIA_MISMATCH", "The video read back from Photos differs from the original export.", 1, **match
        )
    return {
        "passed": True,
        "device": box.state()["device"],
        "ios": box.state()["runtime"],
        "inputSHA256": binary_digest(movie),
        "outputSHA256": info["sha256"],
        "checks": checks["checks"],
        "media": checks["media"],
        "grantBeforeLaunch": granted["appState"],
        "cancelPreserved": True,
        "savedToPhotos": True,
        "reimport": {
            "durationMs": saved_ms,
            "speedPercent": 100,
            "parts": 1,
            "sha256": readback["sha256"],
            "checks": match["checks"],
            "media": match["media"],
        },
    }
