import copy
import hashlib
from pathlib import Path
from unittest.mock import patch

from simharbor import cloud_compare as viewer
from simharbor import cloud_jobs as jobs
from simharbor.common import encode, parse_json
from tests.base import Case

PNG = b"\x89PNG\r\n\x1a\n"
CHECKS = dict.fromkeys(jobs.MEDIA_CHECKS, True)
STATE = {"parts": 2, "durationMs": 3750, "speedPercent": 200, "mono": True, "square": True}
MEDIA = {
    "width": 720,
    "height": 720,
    "video": "h264",
    "audio": "aac",
    "audioRms": 120,
    "frameRate": "30/1",
    "duration": 3.75,
    "containerDuration": 3.75,
    "audioDuration": 3.75,
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Archive:
    """In-memory receipts with independent payloads and metadata."""

    def __init__(self, source):
        self.files = {path: [digest(source), len(source), False] for path in viewer.SOURCES}
        self.results, self.specs, self.payloads = {}, {}, {}
        self.at = "f" * 32
        for n, kind in enumerate(jobs.MOBILE, 1):
            key = str(n) * 32
            job = {
                "jobId": key,
                "kind": kind,
                "name": "sample",
                "revision": self.at,
                "attempt": 1,
                "phase": "verified",
                "current": True,
            }
            spec = {
                "kind": kind,
                "suite": jobs.CUTLEAF,
                "subdir": kind,
                "touchrig": kind != "harmony",
                "debug": True,
            }
            if kind != "ios":
                spec["package"] = "dev.simharbor.cutleaf"
            self.specs[key] = jobs.validate(spec)
            movie = kind.encode()
            accepted = {
                "suite": jobs.CUTLEAF,
                "checks": CHECKS,
                "state": STATE,
                "media": MEDIA,
                "speedMs": 4571,
                "sha256": digest(movie),
                "sourceSha256": digest(source),
            }
            evidence = {
                "backend": jobs.DEBUGGERS[kind],
                "state": "stopped",
                "threads": 3,
                "frames": [{"name": "main"}],
                "variables": 1,
                "resumed": True,
                "detached": True,
            }
            if kind != "ios":
                evidence["forwardRemoved"] = True
            report = {
                "phase": "verified",
                "builder": ["xcode", "gradle", "hvigor"][n - 1],
                "launched": True,
                "released": True,
                "debug": jobs.debug_summary(evidence),
                "acceptance": accepted,
                "flow": {"assertions": 8, "steps": 20},
            }
            bodies = dict.fromkeys(viewer.STILLS, PNG)
            bodies.update({"Cutleaf.mp4": movie, "debug.json": encode(evidence).encode()})
            if kind == "harmony":
                report.update(hapSha256="f" * 64, bundle=spec["package"])
                bodies["state.json"] = encode(
                    dict(STATE, seq=15, exports=1, brightness=0, previewReady=True, previewPositionMs=1200)
                ).encode()
            else:
                fields = (
                    dict(STATE, exports=1, brightness=0, mono=1, square=1)
                    if kind == "ios"
                    else {
                        "durationMs": 3750,
                        "clips": 2,
                        "filter": "Mono",
                        "square": True,
                        "speedPercent": 200,
                        "brightness": 0,
                    }
                )
                report["touchrig"] = {"fresh": True, "seq": 12, "fields": sorted(fields)}
                bodies["touchrig.json"] = encode({"route": "export", "storage": fields}).encode()
            self.payloads[key] = bodies
            self.results[key] = {"job": job, "report": report}
            self.rehash(key)

    def rehash(self, key):
        self.results[key]["artifacts"] = {
            name: {"bytes": len(raw), "sha256": digest(raw)} for name, raw in self.payloads[key].items()
        }

    def call(self, op, **scope):
        if op == "workspace.manifest":
            if scope != {"name": "sample", "at": self.at}:
                raise AssertionError(scope)
            return {"name": "sample", "revision": self.at, "files": self.files}
        return copy.deepcopy({"job.spec": self.specs, "job.result": self.results}[op][scope["jobId"]])

    def artifact(self, key, name):
        return self.payloads[key][name]


class CompareTests(Case):
    def setUp(self):
        super().setUp()
        source = self.root / "Coast.mp4"
        source.write_bytes(b"trusted")
        self.client = Archive(source.read_bytes())
        self.keys = list(self.client.results)
        self.dest = self.root / "exports"
        for fake in (
            patch.object(viewer, "SAMPLE", source),
            patch.object(
                viewer.cloud_frames,
                "read",
                return_value=viewer.cloud_frames.Track(
                    [round(i * 1_000_000 / 30) for i in range(113)], [[0, 100]] * 113
                ),
            ),
            patch.object(viewer.cloud_preview, "analyze", return_value={"passed": True}),
            patch.object(
                viewer.cloud_audio,
                "analyze",
                return_value={"audioLagMs": 0, "envelopeCorrelation": 0.996, "longestSilenceMs": 2},
            ),
            patch.object(
                viewer.media_check, "frames", side_effect=lambda p, t: bytes([len(p.read_bytes())] * 3 + [9] * 3)
            ),
        ):
            fake.start()
            self.addCleanup(fake.stop)
        check = patch.object(
            viewer.media_check, "check", return_value={"passed": True, "checks": CHECKS, "media": MEDIA}
        )
        self.check = check.start()
        self.addCleanup(check.stop)

    def compare(self):
        return viewer.compare(self.client, self.keys[::-1], self.dest)

    def test_include_confirmed_snapshot_resync_without_private_stream_identity(self):
        raw = self.client.results[self.keys[0]]["report"]["touchrig"]
        raw.update(resynced=True, processInstance="private-stream-identity")
        summary = self.compare()
        self.assertIs(summary["platforms"]["ios"]["snapshotResynced"], True)
        self.assertNotIn("snapshotResynced", summary["platforms"]["android"])
        self.assertNotIn("private-stream-identity", Path(summary["report"]).read_text())

    def test_standalone_requires_a_real_split_frame_from_every_platform(self):
        def strict():
            return viewer.compare(self.client, self.keys, self.dest, require_split=True)

        for key, kind in zip(self.keys, jobs.MOBILE):
            # Each untouched platform has only an entry stop.
            self.raises("DEBUG_MISMATCH", strict)
            self.assertFalse(self.dest.exists())
            bodies = self.client.payloads[key]
            body = parse_json(bodies["debug.json"])
            body["frames"][0] = {"name": "split", "file": viewer.SPLIT_FILES[kind], "line": 10}
            bodies["debug.json"] = encode(body).encode()
            self.client.rehash(key)
        self.assertTrue(strict()["agreement"]["passed"])

    def test_review_rechecks_each_export_at_historical_revision_and_escapes_markup(self):
        one = self.client.results[self.keys[0]]
        one["report"]["builder"] = "</script><script>alert(1)</script>"
        for result in self.client.results.values():
            result["job"]["current"] = False
        summary = self.compare()
        self.assertFalse(summary["current"])
        self.assertEqual(list(summary["platforms"]), list(jobs.MOBILE))
        self.assertEqual(len(summary["pairs"]), 3)
        self.assertEqual(summary["pairs"][0]["lumaMae"], 2)
        self.assertEqual(summary["pairs"][0]["frames"]["compared"], 113)
        self.assertEqual(summary["platforms"]["ios"]["frames"]["ptsUs"][-1], 3_733_333)
        self.assertEqual(self.check.call_count, 3)
        self.assertEqual(self.check.call_args.kwargs["reference"].name, "Coast.mp4")
        self.assertEqual(self.check.call_args.kwargs["speed"], 2)
        self.assertEqual((self.dest / "Coast.mp4").read_bytes(), b"trusted")
        self.assertEqual((self.dest / "harmony/Cutleaf.mp4").read_bytes(), b"harmony")
        self.assertEqual(parse_json(Path(summary["report"]).read_bytes())["revision"], self.client.at)
        html = Path(summary["preview"]).read_text()
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("https://", html)
        self.raises("ALREADY_EXISTS", self.compare)

    def test_same_revision_but_different_crop_suites_cannot_be_compared(self):
        self.client.specs[self.keys[1]]["suite"] = jobs.AMBER_SUITES["1:1"]
        self.raises("INVALID_ARGUMENT", self.compare)
        self.client.specs[self.keys[1]]["suite"] = jobs.CROP_SUITES["4:5"]
        self.raises("INVALID_ARGUMENT", self.compare)
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.check.called)

    def test_requires_matching_distinct_job_ids_kinds_revision_and_suite(self):
        self.raises("INVALID_ARGUMENT", viewer.compare, self.client, self.keys[:2], self.dest)
        self.raises("INVALID_ARGUMENT", viewer.compare, self.client, self.keys[:1] * 3, self.dest)
        one = self.client.results[self.keys[0]]
        for change in (
            {"phase": "completed"},
            {"jobId": self.keys[1]},
            {"kind": "android"},
            {"revision": "e" * 32},
            {"name": "other"},
        ):
            with self.subTest(change=change), patch.dict(one["job"], change):
                self.raises("INVALID_ARGUMENT", self.compare)
        self.client.specs[self.keys[0]].pop("suite")
        self.raises("INVALID_ARGUMENT", self.compare)
        self.check.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_rejects_changed_source_artifacts_and_unfinished_debugger(self):
        key = self.keys[0]
        original = self.client.payloads[key]
        for changes in ({"screen.png": PNG + b"stale"}, {"Cutleaf.mp4": b"bad"}):
            with patch.dict(original, changes):
                self.raises("INVALID_ARGUMENT", self.compare)
        with patch.dict(self.client.files, {viewer.SOURCES[-1]: ["e" * 64, 7, False]}):
            self.raises("INVALID_ARGUMENT", self.compare)
        accepted = self.client.results[key]["report"]["acceptance"]
        with patch.dict(accepted, sourceSha256="e" * 64):
            self.raises("INVALID_ARGUMENT", self.compare)
        original["debug.json"] = encode(dict(parse_json(original["debug.json"]), detached=False)).encode()
        self.client.rehash(key)
        self.raises("INVALID_ARGUMENT", self.compare)
        self.check.assert_not_called()

    def test_failed_local_media_check_or_mismatched_timing_leaves_no_partial_directory(self):
        self.check.return_value = {"passed": False, "checks": dict(CHECKS, motionTiming=False), "media": MEDIA}
        self.raises("MEDIA_MISMATCH", self.compare)
        self.assertFalse(self.dest.exists())
        self.check.return_value = {"passed": True, "checks": CHECKS, "media": dict(MEDIA, audioDuration=3.8)}
        self.raises("INVALID_ARGUMENT", self.compare)
        self.assertFalse(self.dest.exists())

    def test_color_requires_cross_device_and_source_agreement_in_each_channel(self):
        live = self.compare()
        platforms, pairs = live["platforms"], live["pairs"]
        for p in platforms.values():
            p["referenceRgbMae"] = [12, 8, 4]
        for pair in pairs:
            pair["frames"].update(meanRgbMae=[10, 1, 3], peakRgbMae=12)
        self.assertTrue(viewer.agreement(platforms, pairs, color=True)["passed"])
        for item, error in (
            (platforms["android"], {"referenceRgbMae": [1, 12.1, 0]}),
            (pairs[0]["frames"], {"meanRgbMae": [0, 0, 10.1]}),
            (pairs[1]["frames"], {"peakRgbMae": 12.01}),
        ):
            with patch.dict(item, error):
                result = viewer.agreement(platforms, pairs, color=True)
                self.assertFalse(result["passed"])
                self.assertEqual([k for k, v in result["checks"].items() if not v], ["color"])

    def test_agreement_requires_all_six_checks_even_when_every_export_is_valid(self):
        live = self.compare()
        platforms, pairs = live["platforms"], live["pairs"]
        other = platforms["android"]
        self.assertTrue(live["agreement"]["passed"])
        for key, group, field, limit, failure in (
            ("preview", other["monitor"], "passed", True, False),
            ("cadence", other["media"], "frameRate", "121/4", "60/1"),
            ("cadence", other["frames"], "count", 113, 112),
            ("cadence", other["frames"], "maxGridDeltaMs", 1, 1.001),
            ("cadence", pairs[0]["frames"], "maxPtsDeltaMs", 1, 1.001),
            ("timing", pairs[2], "videoDeltaMs", 34, 35),
            ("timing", pairs[0], "audioDeltaMs", 24, 24.1),
            ("picture", pairs[1], "lumaMae", 10, 11),
            ("picture", pairs[2], "lumaCorrelation", 0.98, 0.9799),
            ("picture", pairs[0]["frames"], "peakLumaMae", 10, 10.01),
            ("picture", pairs[1]["frames"], "minLumaCorrelation", 0.98, 0.97999),
            ("level", pairs[0], "rmsDeltaDb", 1, 1.01),
            ("sound", other["sound"], "audioLagMs", -50, -60),
            ("sound", other["sound"], "audioLagMs", 50, 60),
            ("sound", other["sound"], "envelopeCorrelation", 0.9, 0.8999),
            ("sound", other["sound"], "longestSilenceMs", 80, 81),
        ):
            with self.subTest(field=field), patch.dict(group, {field: limit}):
                self.assertTrue(viewer.agreement(platforms, pairs)["passed"])
                group[field] = failure
                result = viewer.agreement(platforms, pairs)
                self.assertFalse(result["passed"])
                self.assertEqual([k for k, v in result["checks"].items() if not v], [key])
        for rate in ("30/0", None, "na"):
            with patch.dict(other["media"], frameRate=rate):
                self.raises("MEDIA_MISMATCH", viewer.agreement, platforms, pairs)
