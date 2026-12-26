"""A CLI-only cross-edit run on two new devices. Preserve movies and reports, discard test devices."""

import os
import tempfile
import time
from pathlib import Path

from simharbor.android_device import Device
from simharbor.build import retain_bazel_cache
from simharbor.common import home, locked, mkdir, now, write_json
from simharbor.errors import Failure, require
from simharbor.runtime import binary_digest

from . import android_edits, ios_edits, showcase
from .acceptance import BUNDLE, MOVIE, SAMPLE, Acceptance


def unchanged(path, digest):
    if binary_digest(path) != digest:
        raise Failure("DOCUMENT_CHANGED", "The movie differs from the verified export.", 1)


def exercise(ios, avd, directory, report, note):
    """Each stage consumes the preceding verified artifact, never a preview chosen by an agent."""
    receipt = ios.state()["lastBuild"]
    report["iosBuild"] = {
        k: receipt[k] for k in ("kind", "durationMs", "status", "source", "cache") if k in receipt
    }
    suite = Acceptance(ios, avd)
    report["stage"] = "paired"
    note("Running native tests and verifying two newly exported square movies…")
    result = suite.run(tests=True)
    report["paired"] = {**result, "evidence": str(suite.directory)}
    if result["phase"] != "verified":
        report["phase"] = result["phase"]
        return
    fingerprints = {key: data["sha256"] for key, data in result["platforms"].items()}
    square = suite.directory / "ios" / MOVIE
    unchanged(square, fingerprints["ios"])
    ios.call("app.terminate")
    with locked("android"):
        device = Device()
        state = device.status()
        require(
            state["state"] == "booted"
            and state["avd"] == avd
            and state["package"] == BUNDLE
            and Path(state["project"]).resolve() == SAMPLE / "android",
            "dedicated Cutleaf AVD",
        )
        report["stage"] = "append"
        note("Checking Android import, undo, append and cancellation…")
        folder = mkdir(directory / "append")
        appended = android_edits.exercise(device, folder, from_preview=True)
        require(appended["passed"] and appended["cancelPreserved"], "Android portrait checks")
        unchanged(folder / "square.mp4", fingerprints["android"])
        portrait = folder / "portrait.mp4"
        digest = binary_digest(portrait)
        report["append"] = {**appended, "inputSHA256": fingerprints["android"], "outputSHA256": digest}
        report["stage"] = "iosToAndroid"
        note("Re-editing the iOS square on Android at half speed with audio…")
        dest = mkdir(directory / "ios-to-android")
        android = android_edits.exercise(device, dest, from_preview=False, ios_export=square)
        require(android["passed"], "verified Android re-edit")
        unchanged(square, android["inputSHA256"])
        unchanged(dest / "ios.mp4", fingerprints["ios"])
        unchanged(dest / "roundtrip.mp4", android["outputSHA256"])
        report["iosToAndroid"] = android
    report["stage"] = "androidToIos"
    note("Re-editing the Android portrait on iOS and reimporting the result from Photos…")
    dest = mkdir(directory / "android-to-ios")
    imported = ios_edits.exercise(ios, portrait, dest, appended["portrait"]["duration"])
    require(
        imported["passed"] and imported["savedToPhotos"] and imported["cancelPreserved"], "verified iOS re-edit"
    )
    unchanged(portrait, digest)
    if imported["inputSHA256"] != digest:
        raise Failure("DOCUMENT_CHANGED", "iOS did not receive the verified Android portrait.", 1)
    unchanged(dest / "roundtrip.mp4", imported["outputSHA256"])
    unchanged(dest / "reimported.mp4", imported["reimport"]["sha256"])
    report["androidToIos"] = {**imported, "folder": str(dest)}
    report.update(phase="verified", stage="complete")


@retain_bazel_cache()
def run(start, cleanup, note):
    """The environment override is scoped to this standalone CLI, never a server request."""
    previous = os.environ.get("SIMHARBOR_HOME")
    directory = Path(tempfile.mkdtemp(prefix="cutleaf-cross-", dir=mkdir(home() / "runs")))
    os.environ["SIMHARBOR_HOME"] = str(directory)
    report = {"phase": "blocked", "started": now(), "stage": "setup", "evidence": str(directory)}
    began = time.monotonic()
    try:
        note(f"Isolated cross-check evidence: {directory}")
        ios, avd = start()
        exercise(ios, avd, directory, report, note)
    except Failure as exc:
        report.update(phase="failed" if exc.exit_code == 1 else "blocked", error=exc.public())
    except OSError as exc:
        report["error"] = {"code": "LOCAL_IO", "message": str(exc)}
    finally:
        try:
            require(home() == directory, "temporary cross-check home")
            cleanup()
            report["cleanup"] = {"removed": True}
        except (Failure, OSError) as exc:
            report["cleanup"] = {"removed": False, "error": str(exc)}
            if report["phase"] == "verified":
                report.update(phase="blocked", stage="cleanup")
        finally:
            if previous is None:
                os.environ.pop("SIMHARBOR_HOME", None)
            else:
                os.environ["SIMHARBOR_HOME"] = previous
            report["durationMs"] = round((time.monotonic() - began) * 1000)
            if report["phase"] == "verified":
                try:
                    report["preview"] = str(showcase.render(directory, report))
                except (OSError, Failure) as exc:
                    # Preserve the independent verdict when only the optional viewer failed.
                    report["previewError"] = str(exc)
            write_json(directory / "cross-check.json", report)
    return report
