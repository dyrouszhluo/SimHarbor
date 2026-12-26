"""Android imports, timeline assertions and media checks on a bound Cutleaf AVD."""

import shutil
import time

from simharbor import android, media_check
from simharbor.common import write_json
from simharbor.errors import Failure, require
from simharbor.runtime import binary_digest

from .acceptance import BUNDLE as PACKAGE
from .acceptance import MOVIE, android_stamp, require_android_export
from .acceptance import SAMPLE as CUTLEAF


def tap(target):
    return {"op": "ui.tap", "args": {"target": target}}


def wait(target, label=None):
    args = {"target": target, "timeoutMs": 30000}
    if label is not None:
        args["label"] = label
    return {"op": "ui.wait", "args": args}


def pick(name):
    # Select the exact fresh filename, even if other exports have identical thumbnails.
    return [
        wait("android:id/title", name),
        {"op": "ui.tap", "args": {"label": name}},
    ]


def loading_recents(snapshot):
    # DocumentsUI can show the header before it provides either files or an empty message.
    nodes = snapshot["nodes"]
    return (
        not snapshot.get("truncated", True)
        and any(node["id"] == "header_title" and node["label"] == "Recent files" for node in nodes)
        and not any(node["id"] in ("android:id/title", "message") for node in nodes)
    )


def open_import(device):
    """The first DocumentsUI view on a new AVD can be empty after MediaStore indexed the movie."""

    def open_from_editor():
        require(android.foreground(device) == PACKAGE, "bound editor")
        android.interact(device, "ui.tap", {"target": "media_import"})

    open_from_editor()
    deadline = time.monotonic() + 10
    empty = 0
    while time.monotonic() < deadline:
        try:
            snapshot = android.tree(device)
        except Failure as exc:
            if exc.code != "UI_UNAVAILABLE":
                raise
            empty = 0
        else:
            if snapshot["package"] != android.PICKER or loading_recents(snapshot):
                empty = 0
            elif android.empty_video_recents(snapshot):
                empty += 1
                if empty == 2:
                    require(android.foreground(device) == android.PICKER, "bound video picker")
                    device.command("shell", "input", "keyevent", "KEYCODE_BACK")
                    android.interact(device, "ui.wait", {"target": "media_import", "timeoutMs": 10000})
                    open_from_editor()
                    return True
            else:
                break
        time.sleep(0.35)
    return False


def wait_clip(index, name):
    # Recent files may reorder between reading the picker and delivering the tap.
    return wait(f"clip_{index}", f"Clip {index + 1}, {name}")


def reedit(name):
    return [
        *pick(name),
        wait("player_total", "00:03.75"),
        wait_clip(0, name),
        tap("tool_crop"),
        tap("crop_square"),
        tap("tool_speed"),
        tap("speed_half"),
        wait("player_total", "00:07.50"),
        {"op": "screenshot", "args": {}},
        tap("edit_export"),
        wait("export_done"),
    ]


def append_and_cancel(original, edited):
    return [
        *pick(original),
        wait("player_total", "00:08.00"),
        wait_clip(0, original),
        tap("edit_undo"),
        wait("player_total", "00:03.75"),
        {"op": "screenshot", "args": {}},
        tap("edit_redo"),
        wait("player_total", "00:08.00"),
        wait_clip(0, original),
        tap("media_append"),
        *pick(edited),
        wait("player_total", "00:11.75"),
        wait_clip(0, original),
        wait_clip(1, edited),
        tap("tool_crop"),
        tap("crop_portrait"),
        tap("player_mute"),
        tap("edit_export"),
        tap("export_cancel"),
        wait("edit_export"),
    ]


def exercise(device, folder, from_preview, ios_export=None):
    reports = []

    def verify(path):
        result = android.verify(device, path)
        require(result["phase"] == "verified", "verified Android flow")
        reports.append(result["report"])

    def flow(name, steps):
        path = folder / (name + ".json")
        write_json(path, {"steps": steps})
        verify(path)

    def check(path, **expected):
        result = media_check.check(path, **expected)
        write_json(path.with_suffix(".json"), result)
        if not result["passed"]:
            raise Failure("MEDIA_MISMATCH", "Decoded movie failed validation.", 1, **result)
        return result["media"]

    square = folder / "square.mp4"
    if not from_preview:
        # Preserve any private export before a new main flow replaces it.
        def names(*args):
            return device.command("shell", "run-as", PACKAGE, "ls", "-1", *args).splitlines()

        if "files" in names() and MOVIE in names("files"):
            android.artifact(device, folder / "previous.mp4", MOVIE)
        previous = android_stamp(device)
        if ios_export:
            # For MP4s with an edit list, AAC padding must not extend the timeline.
            source = ios_export.expanduser().resolve(strict=True)
            require(source.is_file() and 0 < source.stat().st_size <= 512 * 1024**2, "local iOS sample")
            staged = folder / "ios.mp4"
            shutil.copyfile(source, staged)
            first = check(
                staged,
                duration=3.75,
                ratio="1:1",
                audio=True,
                mono=True,
                motion=True,
                reference=CUTLEAF / "Media/Coast.mp4",
                speed=2,
            )
            require(abs(first["duration"] - 3.75) < 0.0005, "3.750 second iOS test export")
            name = android.media(device, staged)["name"]
            flow("start", [{"op": "app.launch", "args": {}}, wait("player_total", "00:08.00")])
            reopened = open_import(device)
            flow("reedit", reedit(name))
            require_android_export(device, previous)
            rendered = folder / "roundtrip.mp4"
            info = android.artifact(device, rendered, MOVIE)
            last = check(
                rendered,
                duration=7.5,
                ratio="1:1",
                audio=True,
                mono=True,
                motion=True,
                reference=staged,
                speed=0.5,
            )
            summary = {
                "passed": True,
                "folder": str(folder),
                "reports": reports,
                "pickerReopened": reopened,
                "inputSHA256": binary_digest(staged),
                "outputSHA256": info["sha256"],
                "imported": first,
                "reedit": last,
            }
            write_json(folder / "summary.json", summary)
            return summary
        verify(CUTLEAF / "android/flow.json")
        require_android_export(device, previous)

    before = android.artifact(device, square, MOVIE)
    first = check(
        square,
        duration=3.75,
        ratio="1:1",
        audio=True,
        mono=True,
        motion=True,
        reference=CUTLEAF / "Media/Coast.mp4",
        speed=2,
    )
    flow(
        "save",
        [
            wait("export_done"),
            tap("export_save"),
            wait("export_save", "Saved to Movies/Cutleaf"),
            tap("export_done"),
            wait("player_total", "00:03.75"),
        ],
    )

    # Stage new copies so the picker places both near the top of Recent files.
    coast = folder / "coast.mp4"
    shutil.copyfile(CUTLEAF / "Media/Coast.mp4", coast)
    original = android.media(device, coast)["name"]
    edited = android.media(device, square)["name"]
    require(original != edited, "distinct injected movies")
    reopened = open_import(device)
    flow("edit", append_and_cancel(original, edited))
    cancelled = android.artifact(device, folder / "after-cancel.mp4", MOVIE)
    if cancelled["sha256"] != before["sha256"]:
        raise Failure("EXPORT_CHANGED", "Cancellation changed the previous export.", 1)

    previous = android_stamp(device)
    flow("export", [tap("edit_export"), wait("export_done")])
    require_android_export(device, previous)
    portrait = folder / "portrait.mp4"
    android.artifact(device, portrait, MOVIE)
    last = check(portrait, duration=11.75, ratio="9:16", motion=True, silent=True, color=True)
    # Inspect both sides of the splice. Overall colour alone cannot verify the appended clip.
    chroma = [media_check.visual_metrics(media_check.frames(portrait, 2, start=t))["meanChroma"] for t in (5, 9)]
    if not (chroma[0] >= 8 and chroma[1] <= 4):
        raise Failure("SPLICE_MISMATCH", "Expected colour followed by monochrome.", 1, chroma=chroma)
    summary = {
        "passed": True,
        "folder": str(folder),
        "reports": reports,
        "square": first,
        "portrait": last,
        "cancelPreserved": True,
        "pickerReopened": reopened,
        "chroma": chroma,
    }
    write_json(folder / "summary.json", summary)
    return summary
