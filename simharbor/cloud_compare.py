"""Materialize a self-contained comparison from three pinned native Cutleaf receipts."""

import hashlib
import math
import shutil
from fractions import Fraction
from itertools import combinations
from pathlib import Path

from . import cloud_audio, cloud_frames, cloud_jobs, cloud_preview, media_check
from . import workspace_store as store
from .cloud_access import revision
from .cloud_client import validate_manifest
from .common import checked_name, encode, new_directory, parse_json
from .errors import Failure, require

ROOT = Path(__file__).resolve().parent
SOURCES = ("Media/Coast.mp4", "ios/Resources/Coast.mp4", "harmony/entry/src/main/resources/rawfile/Coast.mp4")
SAMPLE = ROOT.parent / "examples/Cutleaf" / SOURCES[0]
MOVIE = "Cutleaf.mp4"
STILLS = ("screen.png", "timeline.png", "export.png")
SPLIT_FILES = {"ios": "Editor.swift", "android": "Project.java", "harmony": "Project.ets"}


def _inputs(client, job_ids):
    require(isinstance(job_ids, list) and len(job_ids) == 3, "three native job IDs")
    require(len({revision(key) for key in job_ids}) == 3, "distinct job IDs")
    inputs = {}
    for key in job_ids:
        receipt = client.call("job.result", jobId=key)
        require(isinstance(receipt, dict) and isinstance(receipt.get("job"), dict), "native job receipt")
        job = receipt["job"]
        kind = job.get("kind")
        require(
            kind in cloud_jobs.MOBILE
            and kind not in inputs
            and job.get("jobId") == key
            and job.get("phase") == "verified"
            and type(job.get("current")) is bool
            and type(job.get("attempt")) is int
            and job["attempt"] > 0,
            "one verified iOS, Android and HarmonyOS job",
        )
        spec = cloud_jobs.validate(client.call("job.spec", jobId=key))
        require(spec["kind"] == kind and spec.get("suite") in cloud_jobs.CROPS, "native Cutleaf suite")
        inputs[kind] = (receipt, spec)
    suites = {spec["suite"] for _, spec in inputs.values()}
    require(len(suites) == 1, "same Cutleaf crop and look on all three devices")
    crop = cloud_jobs.CROPS[suites.pop()]
    scopes = {
        (checked_name(r["job"].get("name")), revision(r["job"].get("revision"))) for r, _ in inputs.values()
    }
    require(len(scopes) == 1, "same workspace and revision")
    name, at = scopes.pop()
    manifest = validate_manifest(client.call("workspace.manifest", name=name, at=at), name, at)
    source = SAMPLE.read_bytes()
    digest = hashlib.sha256(source).hexdigest()
    for path in SOURCES:
        require(manifest["files"].get(path, [])[:2] == [digest, len(source)], "pinned stock Coast.mp4")
    return (
        inputs,
        source,
        {"workspace": name, "revision": at, "sourceSha256": digest, "crop": crop.ratio, "look": crop.look},
    )


def _download(client, receipt, spec, source_hash, target):
    job, report, records = receipt["job"], receipt.get("report"), receipt.get("artifacts")
    state = "state.json" if job["kind"] == "harmony" else "touchrig.json"
    expected = {MOVIE, state, *STILLS}
    if spec.get("debug"):
        expected.add("debug.json")
    require(
        type(report) is dict
        and report.get("phase") == "verified"
        and isinstance(report.get("builder"), str)
        and 0 < len(report["builder"]) <= 96
        and type(records) is dict
        and expected <= records.keys()
        and len(records) <= 64,
        "complete verified native artifacts",
    )
    # Client.artifact verifies its own fresh receipt. Also bind every byte to
    # the original receipt before trusting any reported UI or debugger evidence.
    bodies = {}
    remaining = store.FILE_LIMIT
    for path, ref in records.items():
        store.relative(path)
        require(
            type(ref) is dict and type(ref.get("bytes")) is int and 0 < ref["bytes"] <= remaining,
            "bounded artifact",
        )
        data = client.artifact(job["jobId"], path)
        require(
            type(data) is bytes
            and len(data) == ref["bytes"]
            and hashlib.sha256(data).hexdigest() == ref.get("sha256"),
            "original artifact digest and size",
        )
        remaining -= len(data)
        bodies[path] = data
    cloud_jobs.validate_result(spec, report, bodies, job=job)
    accepted = report.get("acceptance")
    require(
        type(accepted) is dict
        and accepted.get("sourceSha256") == source_hash
        and accepted.get("sha256") == records[MOVIE]["sha256"],
        "pinned Cutleaf input and output",
    )
    target.mkdir()
    # Never materialize arbitrary worker-selected paths in a browsable folder.
    for path in expected:
        (target / path).write_bytes(bodies[path])
    return {key: {f: records[key][f] for f in ("bytes", "sha256")} for key in sorted(expected)}


def _measure(movie, reference, accepted):
    crop = cloud_jobs.CROPS[accepted["suite"]]
    result = media_check.check(
        movie,
        duration=3.75,
        ratio=crop.ratio,
        audio=True,
        mono=crop.mono,
        color=not crop.mono,
        motion=True,
        reference=reference,
        speed=2,
    )
    checks, media = result["checks"], result["media"]
    if not result["passed"] or not all(checks.values()):
        raise Failure("MEDIA_MISMATCH", "An export failed independent decoding.", 1, checks=checks)
    require(set(checks) == set(crop.media_checks) and accepted["checks"] == checks, "matching media checks")
    prior = accepted["media"]
    require(
        all(media[k] == prior.get(k) for k in ("width", "height"))
        and all(
            type(prior.get(k)) in (int, float) and abs(media[k] - prior[k]) <= 0.01
            for k in ("duration", "containerDuration", "audioDuration")
        ),
        "matching track dimensions and timing",
    )
    return result


def _pair(left, right, platforms, samples, tracks):
    a, b = platforms[left]["media"], platforms[right]["media"]
    errors = [abs(x - y) for x, y in zip(samples[left], samples[right])]
    return {
        "left": left,
        "right": right,
        "lumaMae": round(sum(errors) / len(errors), 3),
        "lumaCorrelation": media_check.correlation(samples[left], samples[right]),
        "frames": cloud_frames.compare(tracks[left], tracks[right]),
        "videoDeltaMs": round(abs(a["duration"] - b["duration"]) * 1000, 2),
        "audioDeltaMs": round(abs(a["audioDuration"] - b["audioDuration"]) * 1000, 2),
        "rmsDeltaDb": round(abs(20 * math.log10(a["audioRms"] / b["audioRms"])), 2),
    }


def agreement(platforms, pairs, *, color=False):
    """Stock Coast acceptance tolerances. Independent of the worker's own verdict."""
    require(set(platforms) == set(cloud_jobs.MOBILE) and len(pairs) == 3, "all three native exports")
    items = list(platforms.values())
    try:
        rates = [float(Fraction(str(item["media"]["frameRate"]))) for item in items]
    except (ZeroDivisionError, ValueError, OverflowError, KeyError):
        raise Failure("MEDIA_MISMATCH", "Missing or invalid frame rate.", 1) from None
    checks = {
        "preview": all(p["monitor"]["passed"] for p in items),
        # 3.75 seconds at 30 Hz includes a partial 113th frame.
        "cadence": all(abs(rate - cloud_frames.FPS) <= 0.25 for rate in rates)
        and all(p["frames"]["count"] == cloud_frames.COUNT and p["frames"]["maxGridDeltaMs"] <= 1 for p in items)
        and all(p["frames"]["maxPtsDeltaMs"] <= 1 for p in pairs),
        "timing": all(p["videoDeltaMs"] <= 34 and p["audioDeltaMs"] <= 24 for p in pairs),
        "picture": all(
            p["lumaMae"] <= 10
            and p["lumaCorrelation"] >= 0.98
            and p["frames"]["peakLumaMae"] <= 10
            and p["frames"]["minLumaCorrelation"] >= 0.98
            for p in pairs
        ),
        "level": all(p["rmsDeltaDb"] <= 1 for p in pairs),
        "sound": all(
            abs(p["sound"]["audioLagMs"]) <= 50
            and p["sound"]["envelopeCorrelation"] >= 0.9
            and p["sound"]["longestSilenceMs"] <= 80
            for p in items
        ),
    }
    if color:
        checks["color"] = all(max(p["referenceRgbMae"]) <= 12 for p in items) and all(
            max(p["frames"]["meanRgbMae"]) <= 10 and p["frames"]["peakRgbMae"] <= 12 for p in pairs
        )
    return {"passed": all(checks.values()), "checks": checks}


def measure_exports(folder, reference, suite, accepted):
    """Decode local evidence. This neither launches nor attests a native job."""
    crop = cloud_jobs.CROPS[suite]
    color = not crop.mono
    if color:
        ratio = media_check.ratio_pair(crop.ratio)
        expected = cloud_frames.amber_reference(media_check.frames(reference, 7.5, crop=ratio))
    decoded, samples, tracks = {}, {}, {}
    for kind in cloud_jobs.MOBILE:
        target = folder / kind
        movie = target / MOVIE
        measured = _measure(movie, reference, dict(accepted[kind], suite=suite))
        rgb = media_check.frames(movie, measured["media"]["duration"])
        samples[kind] = media_check.luma(rgb)
        tracks[kind] = cloud_frames.read(movie, color=color)
        decoded[kind] = {
            "monitor": cloud_preview.analyze(target, mono=crop.mono),
            "frames": tracks[kind].summary(),
            "sound": cloud_audio.analyze(movie, reference),
            **measured,
        }
        if color:
            decoded[kind]["referenceRgbMae"] = cloud_frames.rgb_mae(rgb, expected)
    pairs = [_pair(a, b, decoded, samples, tracks) for a, b in combinations(cloud_jobs.MOBILE, 2)]
    return decoded, pairs, agreement(decoded, pairs, color=color)


def _render(stage, summary):
    # Classic local scripts work when opening index.html via file://. Keep
    # data inert even if a supplied string contains an HTML end tag.
    payload = encode(summary)
    (stage / "comparison.json").write_text(payload + "\n", encoding="utf-8")
    template = (ROOT / "web/trio-compare.html").read_text(encoding="utf-8")
    html = template.replace("{{DATA}}", payload.replace("<", "\\u003c"))
    (stage / "index.html").write_text(html, encoding="utf-8")
    for suffix in ("css", "js"):
        shutil.copyfile(ROOT / f"web/trio-compare.{suffix}", stage / f"trio-compare.{suffix}")


def compare(client, job_ids: list, out: Path, *, require_split=False) -> dict:
    dest = Path(out).expanduser().absolute()
    store.check_project_location(dest.resolve())
    with new_directory(dest) as stage:
        inputs, source, common = _inputs(client, job_ids)
        reference = stage / "Coast.mp4"
        reference.write_bytes(source)
        platforms, acceptances = {}, {}
        for kind in cloud_jobs.MOBILE:
            receipt, spec = inputs[kind]
            target = stage / kind
            records = _download(client, receipt, spec, common["sourceSha256"], target)
            job, report = receipt["job"], receipt["report"]
            accepted = report["acceptance"]
            acceptances[kind] = accepted
            observation = {}
            if kind != "harmony" and report.get("touchrig", {}).get("resynced") is True:
                observation["snapshotResynced"] = True
            if kind == "ios" and report.get("builder") == "bazel" and "cache" in report:
                cache = report["cache"]
                fields = ("diskHits", "remoteHits", "incrementalHits")
                require(
                    type(cache) is dict and all(type(cache.get(k)) is int and cache[k] >= 0 for k in fields),
                    "Bazel hit counts",
                )
                observation["cache"] = {k: cache[k] for k in fields}
            if spec.get("debug"):
                raw = parse_json((target / "debug.json").read_bytes())
                observation["debug"] = {**report["debug"], "top": raw["frames"][0], "variables": raw["variables"]}
            if require_split:
                # The standalone workflow promises a business breakpoint.
                # Historical media-only comparisons may predate this probe.
                top = observation.get("debug", {}).get("top", {})
                if top.get("name") != "split" or top.get("file") != SPLIT_FILES[kind] or not top.get("line"):
                    raise Failure("DEBUG_MISMATCH", f"Missing {kind} split breakpoint evidence.", 1)
            platforms[kind] = {
                "jobId": job["jobId"],
                "attempt": job["attempt"],
                "artifacts": records,
                "builder": report["builder"],
                "flow": {k: report["flow"][k] for k in ("steps", "assertions")},
                **({"tests": report["tests"]} if spec["test"] else {}),
                **observation,
                **({"elapsedMs": report["elapsedMs"]} if type(report.get("elapsedMs")) is int else {}),
                **{k: accepted[k] for k in ("sha256", "state", "speedMs")},
            }
        suite = inputs["ios"][1]["suite"]
        decoded, pairs, verdict = measure_exports(stage, reference, suite, acceptances)
        for kind in cloud_jobs.MOBILE:
            platforms[kind].update(decoded[kind])
        current = all(receipt["job"]["current"] for receipt, _ in inputs.values())
        summary = {
            **common,
            "current": current,
            "platforms": platforms,
            "pairs": pairs,
            "agreement": verdict,
        }
        _render(stage, summary)
    return {**summary, "preview": str(dest / "index.html"), "report": str(dest / "comparison.json")}
