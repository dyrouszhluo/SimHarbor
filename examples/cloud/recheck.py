"""Check the bundled Cutleaf recording or a saved five-crop directory without Docker or an SDK."""

import argparse
import hashlib
import json
from itertools import combinations
from pathlib import Path

from examples.cloud import cutleaf_matrix
from simharbor import cloud_client, cloud_compare, cloud_jobs, media_check, workspace_store
from simharbor.cloud_access import revision
from simharbor.common import checked_name, parse_json
from simharbor.errors import Failure, require

ROOT = Path(__file__).resolve().parent / "replay"
SUITE = cloud_jobs.AMBER_SUITES["4:5"]
REPOSITORY = ROOT.parents[2]


def native_fingerprint(project):
    """Fingerprint the five tested source roots using the Workspace import rules."""
    entries = workspace_store.scan(project, ["oh_modules", "*/oh_modules"])
    files, _ = cloud_client.publication(
        (path, body, mode)
        for path, body, mode in entries
        if path.split("/", 1)[0] in ("ios", "android", "harmony", "Tests", "Media")
    )
    manifest = json.dumps(files, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {"files": len(files), "sha256": hashlib.sha256(manifest.encode()).hexdigest()}


def _bytes(path):
    require(
        not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= workspace_store.FILE_LIMIT,
        f"bounded regular file {path.name}",
    )
    return path.read_bytes()


def verify(folder=ROOT, suite=SUITE):
    """Only read fixed paths. A record can establish consistency, not authorship or freshness."""
    crop = cloud_jobs.CROPS[suite]
    require(not folder.is_symlink(), "local recording directory")
    report = parse_json(_bytes(folder / "comparison.json"))
    require(
        report["crop"] == crop.ratio
        and report["look"] == crop.look
        and set(report["platforms"]) == set(cloud_jobs.MOBILE)
        and [(p["left"], p["right"]) for p in report["pairs"]] == list(combinations(cloud_jobs.MOBILE, 2)),
        f"the recorded {crop.ratio} {crop.look} comparison",
    )
    require(
        report["agreement"] == cloud_compare.agreement(report["platforms"], report["pairs"], color=not crop.mono)
        and report["agreement"]["passed"],
        "recorded results match the acceptance criteria",
    )
    source = cloud_compare.SAMPLE.read_bytes()
    require(hashlib.sha256(source).hexdigest() == report["sourceSha256"], "bundled Coast source digest")
    count = 0
    for kind in cloud_jobs.MOBILE:
        app = report["platforms"][kind]
        require(not (folder / kind).is_symlink(), f"local {kind} directory")
        require(
            app["passed"] is True
            and (app["media"]["width"], app["media"]["height"]) == (crop.width, crop.height)
            and set(app["checks"]) == set(crop.media_checks)
            and all(check is True for check in app["checks"].values()),
            f"{kind} export dimensions and checks",
        )
        if kind == "android" or (kind == "ios" and app["builder"] == "xcode"):
            cloud_jobs.check_native_tests(kind, app["tests"])
        else:
            require("tests" not in app, f"unexpected {kind} test counts")
        state = "state.json" if kind == "harmony" else "touchrig.json"
        names = {cloud_compare.MOVIE, *cloud_compare.STILLS, state, "debug.json"}
        require(set(app["artifacts"]) == names, "six files per platform")
        require(app["artifacts"][cloud_compare.MOVIE]["sha256"] == app["sha256"], "output digest")
        artifacts = {}
        for name in sorted(names):
            raw = _bytes(folder / kind / name)
            expected = app["artifacts"][name]
            require(
                len(raw) == expected["bytes"] and hashlib.sha256(raw).hexdigest() == expected["sha256"],
                f"size and SHA-256 of {kind}/{name}",
            )
            if name.endswith(".json"):
                artifacts[name] = parse_json(raw)
            count += 1
        debug = artifacts["debug.json"]
        top = debug["frames"][0]
        require(
            debug["backend"] == cloud_jobs.DEBUGGERS[kind]
            and debug["state"] == "stopped"
            and debug["resumed"] is True
            and debug["detached"] is True
            and app["debug"]
            == {
                "backend": debug["backend"],
                "resumed": True,
                "detached": True,
                "top": top,
                "frames": len(debug["frames"]),
                "variables": debug["variables"],
            }
            and top["name"] == "split"
            and top["file"] == cloud_compare.SPLIT_FILES[kind]
            and type(top["line"]) is int
            and top["line"] > 0,
            f"{kind} split stop and resume",
        )
        observed = artifacts[state] if kind == "harmony" else artifacts[state]["storage"]
        require(cloud_jobs.check_state(kind, observed, suite) == app["state"], f"{kind} edit state")
    return report, count


def _result(folder, suite, report, count, decode):
    result = {
        "recordedRevision": report["revision"],
        "verifiedArtifacts": count,
        "sourceSha256": report["sourceSha256"],
        "decoded": False,
    }
    if decode:
        if not media_check.available():
            raise Failure("TOOL_MISSING", "Install FFmpeg and ffprobe to use --decode.", 3)
        platforms, pairs, verdict = cloud_compare.measure_exports(
            folder, cloud_compare.SAMPLE, suite, report["platforms"]
        )
        result.update(
            decoded=True,
            frames={kind: p["frames"]["count"] for kind, p in platforms.items()},
            minLumaCorrelation=min(p["frames"]["minLumaCorrelation"] for p in pairs),
            peakLumaMae=max(p["frames"]["peakLumaMae"] for p in pairs),
            maxAudioLagMs=max(abs(p["sound"]["audioLagMs"]) for p in platforms.values()),
            agreement=verdict,
        )
        if not cloud_jobs.CROPS[suite].mono:
            result["peakRgbMae"] = max(p["frames"]["peakRgbMae"] for p in pairs)
    return result


def recheck(decode, folder=ROOT):
    report, count = verify(folder)
    return _result(folder, SUITE, report, count, decode)


def recheck_matrix(folder, decode):
    """Bind each fixed subdirectory to its row before decoding any movie."""
    matrix = parse_json(_bytes(folder / "matrix.json"))
    require(set(matrix["crops"]) == set(cutleaf_matrix.SIZES), "all five crops")
    require(matrix["profile"] in ("xcode", "bazel"), "iOS build profile")
    name, at = checked_name(matrix["workspace"]), revision(matrix["revision"])
    source = cloud_compare.SAMPLE.read_bytes()
    jobs, batches, recordings = set(), set(), {}
    for crop in cutleaf_matrix.SIZES:
        # Never evaluate a path or URL from imported JSON or HTML.
        path = folder / crop.replace(":", "x")
        suite = cloud_jobs.CROP_SUITES[crop]
        report, count = verify(path, suite)
        require(
            report["workspace"] == name
            and report["revision"] == at
            and report["sourceSha256"] == matrix["sourceSha256"]
            and _bytes(path / "Coast.mp4") == source,
            f"{crop} original project, revision and clip",
        )
        row = matrix["crops"][crop]
        batch = revision(row["batchId"])
        require(
            row == cutleaf_matrix.summarize(dict(report, batchId=batch), crop)
            and row["builders"] == {"ios": matrix["profile"], "android": "gradle", "harmony": "hvigor"},
            f"{crop} row matches the three recorded jobs",
        )
        jobs.update(revision(key) for key in row["jobs"].values())
        batches.add(batch)
        recordings[crop] = path, suite, report, count
    require(len(jobs) == 15 and len(batches) == 5, "distinct batch and job identifiers")
    results = {crop: _result(*data, decode) for crop, data in recordings.items()}
    return {
        "recordedRevision": at,
        "verifiedArtifacts": sum(row["verifiedArtifacts"] for row in results.values()),
        "decoded": decode,
        "crops": results,
        "passed": not decode or all(row["agreement"]["passed"] for row in results.values()),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decode", action="store_true", help="also remeasure all frames, screenshots and sound")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--matrix", type=Path, metavar="DIR", help="check a complete cutleaf_matrix.py output")
    mode.add_argument(
        "--sources", action="store_true", help="also compare native source files with the recorded build"
    )
    try:
        args = parser.parse_args(argv)
        result = recheck_matrix(args.matrix, args.decode) if args.matrix else recheck(args.decode)
        if args.sources:
            history = parse_json(_bytes(REPOSITORY / "docs/measurements/cutleaf-canvas.json"))
            require(history["revision"] == result["recordedRevision"], "the same recording revision")
            tree = native_fingerprint(REPOSITORY / "examples/Cutleaf")
            result.update(nativeTree=tree, sourcesMatch=tree == history["nativeTree"])
    except (Failure, OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, indent=2))
    if args.matrix:
        return 0 if result["passed"] else 1
    return (
        0 if result.get("sourcesMatch", True) and (not result["decoded"] or result["agreement"]["passed"]) else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
