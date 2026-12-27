"""Build a local motion lab from the measured system controls shipped with the examples."""

import argparse
import sys
from pathlib import Path

from . import motion_compare, motion_fit, motion_rgb, motion_sync, system_motion
from .common import atomic, encode, write_json
from .errors import Failure
from .motion_example import EXAMPLES, Example


def _pair(root, prefix, platform, *, lossless=False):
    system, replica = [
        motion_compare._read(root / f"{prefix}-{side}.json", platform) for side in ("system", "replay")
    ]
    limits = motion_fit.limits_for("y", peak=2 if lossless and platform == "ios" else 1, max_gap_ms=25)
    check = motion_sync.compare(system, replica, "y", limits, same_frame=True)
    frames = None
    if lossless:
        frames = motion_rgb.load(root / f"{prefix}-frames.json", check["recordingId"], platform)
        motion_rgb.attach(check, frames)
    return check, frames


def _save(path, check, frames=None):
    atomic(path.with_suffix(".html"), motion_sync.viewer(check, frames))
    write_json(path.with_suffix(".json"), check)


def _sample(check, expected):
    if check["outcome"] != expected:
        raise Failure("SAMPLE_CHANGED", "The measured examples no longer produce their expected verdicts.", 3)


def _series(out, platform):
    """Repeat the full calibrated experiment using its original input files."""
    device = Example(platform, calibrated=True)
    clock, attempts = {"ios": ("display", 3), "android": ("pixel-ms", 6)}[platform]
    out.mkdir(mode=0o700)
    run = system_motion.experiment(
        device, out, motion_fit.limits_for("y", max_gap_ms=25), 3, attempts, calibrate=clock
    )
    _sample(run, "passed")
    system_motion.paired_probes(device, out, run, True, rgb=True)
    system_motion.publish(out, run)
    _sample(run, "passed")
    device.verify_series(out, run)
    trials = run["probeAttempts"]
    valid = [item["rgb"] for item in trials if item["outcome"] == "passed"]
    return {
        "clock": clock,
        "reference": run["reference"],
        "playbackSha256": run["playbackSha256"],
        "rounds": len(valid),
        "inconclusive": len(trials) - len(valid),
        "framesCompared": sum(rgb["framesCompared"] for rgb in valid),
        "framesDifferent": sum(rgb["framesDifferent"] for rgb in valid),
    }


def generate(out):
    """Replay every positive and negative control without access to a device or the network."""
    try:
        out.mkdir(mode=0o700)
    except FileExistsError:
        raise Failure("ALREADY_EXISTS", "Choose a new evidence directory.") from None
    report = {"source": "example", "platforms": {}}
    gallery = {}
    for platform in ("ios", "android", "harmony"):
        folder = out / platform
        folder.mkdir(mode=0o700)
        print(f"Rechecking {platform} (the linear control must fail)", file=sys.stderr)
        run = system_motion.experiment(Example(platform), folder, motion_fit.limits_for("y", max_gap_ms=25), 1, 1)
        _sample(run, "passed")
        system_motion.publish(folder, run)
        pair, _ = _pair(EXAMPLES / platform, "sync", platform)
        _save(folder / "sync", pair)
        _sample(pair, "failed" if platform == "harmony" else "passed")
        info = report["platforms"][platform] = {
            "durationMs": run["features"]["durationMs"],
            "reference": run["reference"],
            "fit": run["outcome"],
            "sync": pair["outcome"],
            "peak": pair.get("peak", pair.get("observedPeak")),
            "unit": pair["unit"],
            "gaps": len(pair.get("gaps", [])),
        }
        if platform == "harmony":
            if "peak" not in pair["reasons"] or not info["gaps"]:
                raise Failure("SAMPLE_CHANGED", "Expected an observed violation and a sampling gap.", 3)
            continue
        info["calibrated"] = _series(folder / "calibrated", platform)
        source = EXAMPLES / platform / ("layers" if platform == "ios" else "rgb")
        for name, expected in (("match", "passed"), ("mismatch", "failed")):
            check, frames = _pair(source, name, platform, lossless=True)
            _save(folder / name, check, frames)
            _sample(check, expected)
            rgb = check["rgb"]
            if not (
                rgb["probeOutcome"] == "passed"
                and rgb["pathMatched"]
                and rgb.get("clockMatched", True)
                and bool(rgb["framesDifferent"]) == (expected == "failed")
            ):
                raise Failure(
                    "SAMPLE_CHANGED", "Expected complete, timed observations with a known RGB verdict.", 3
                )
            info[name] = {k: rgb[k] for k in ("outcome", "framesCompared", "framesDifferent", "maxChangedPixels")}
            if platform == "ios":
                gallery[name] = [
                    {k: f[k] for k in ("png", "timesMs", "changedPixels", "systemY", "replayY")} for f in frames
                ]
    if sum(len(r["timesMs"]) for r in gallery["match"]) != sum(len(r["timesMs"]) for r in gallery["mismatch"]):
        raise Failure("SAMPLE_CHANGED", "Expected equally long example sequences.", 3)
    template = Path(__file__).with_name("web").joinpath("motion-demo.html").read_text(encoding="utf-8")
    payload = (
        encode({"summary": report, "samples": gallery})
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("&", r"\u0026")
    )
    write_json(out / "summary.json", report)
    atomic(out / "index.html", template.replace("__DEMO_JSON__", payload).encode())
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", required=True, type=Path, help="New directory for the standalone HTML and exported curves"
    )
    args = parser.parse_args(argv)
    out = args.out.expanduser().absolute()
    try:
        report = generate(out)
    except (Failure, OSError) as exc:
        error = (
            exc
            if isinstance(exc, Failure)
            else Failure("IO_ERROR", "Cannot read examples or write the report.", 3)
        )
        print(encode({"ok": False, "error": error.public()}))
        return error.exit_code
    print(encode({"ok": True, "data": {**report, "report": str(out / "index.html")}}))
    return 0
