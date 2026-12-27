import hashlib
import os
import uuid
from unittest.mock import Mock, patch

from examples.Cutleaf.tools import acceptance
from simharbor import lab, lab_snapshot, lab_verify, workspace_mcp, workspace_store
from simharbor.common import home, mkdir, write_json
from tests.base import Case


class SnapshotLab(Case):
    def setUp(self):
        super().setUp()
        lab.directory()
        source = mkdir(self.root / "sample")
        mkdir(source / "ios/Resources").joinpath("Coast.mp4").write_bytes(b"fixture")
        (source / "ios/simharbor.json").write_text("{}")
        mkdir(source / "Tests").joinpath("ios-task.json").write_text("untrusted replacement")
        mkdir(source / "Media").joinpath("Coast.mp4").write_bytes(b"fixture")
        mkdir(source / "android/app").joinpath("build.gradle").write_text("")
        self.base = workspace_store.initialize("movie", source)["revision"]
        self.branch = workspace_store.Workspace("movie")
        self.ref = lab_snapshot.pin("movie", None, False)
        self.job = {"run": uuid.uuid4().hex, "workspace": self.ref}
        lab_snapshot.prepare(self.job)
        self.stage = lab_snapshot.folder(self.job["run"])

    def test_worker_has_own_home_and_uses_trusted_scenarios(self):
        before = home()
        with patch.dict(os.environ):
            project, ref = lab_snapshot.bind(self.job["run"])
            self.assertEqual(ref, self.ref)
            self.assertEqual(project, self.stage / "source")
            self.assertEqual(home(), self.stage / "worker")
            self.assertNotEqual(before, home())
            suite = acceptance.Acceptance(Mock(), "emulator", project=project)
            self.assertEqual(len(suite.scenarios), 3)
            self.assertEqual(suite.android_flow, (acceptance.SAMPLE / "android/flow.json").read_bytes())
        self.raises("INVALID_ARGUMENT", lab_snapshot.folder, "../home")
        self.raises("ALREADY_EXISTS", lab_snapshot.prepare, self.job)

    def test_stop_needs_matching_ownership_and_both_devices_released(self):
        self.raises("INVALID_ARGUMENT", lab.stop, self.job, True)
        marker = self.stage / "owner.json"
        write_json(marker, {**self.job, "run": "old"})
        self.raises("INVALID_ARGUMENT", lab_snapshot.release, self.job)
        write_json(marker, self.job)
        owned = mkdir(self.stage / "worker/android") / "device.json"
        write_json(owned, {})
        self.raises("INVALID_ARGUMENT", lab_snapshot.release, self.job)
        owned.unlink()
        lab_snapshot.release(self.job)
        self.assertFalse(self.stage.exists())
        self.assertEqual(self.branch.status()["revision"], self.base)

    def report(self, movie=b"mp4"):
        identity = uuid.uuid4().hex
        output = mkdir(self.stage / "worker/runs" / ("cutleaf-" + identity) / "ios")
        (output / "render.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (output / "Cutleaf.mp4").write_bytes(movie)
        return {
            "evidenceId": identity,
            "phase": "verified",
            "platforms": {
                "ios": {
                    "phase": "verified",
                    "sha256": hashlib.sha256(movie).hexdigest(),
                    "download": {"verified": True},
                }
            },
        }

    def test_head_can_move_without_mislabeling_acceptance(self):
        def verify(client, observations):
            observations["ios"] = {"storage": {"parts": 2}}
            self.branch.commit(self.base, {"plan.md": "new plan"})
            return self.report()

        with patch.object(lab_verify, "verify", side_effect=verify):
            report = lab_snapshot.verify(self.job, Mock())
        self.assertFalse(report["current"])
        self.assertEqual(report["revision"], self.base)
        self.assertEqual(set(report["artifacts"]), {"ios.mp4", "ios.png", "acceptance.json", "touchrig.json"})
        lab_snapshot.release(self.job)
        result = self.branch.result(report["runId"], "ios.mp4", self.root / "saved.mp4")
        self.assertFalse(result["current"])
        self.assertEqual((self.root / "saved.mp4").read_bytes(), b"mp4")
        self.raises("INVALID_ARGUMENT", self.branch.apply, report["runId"], self.base, ["ios.mp4"])
        mcp = workspace_mcp.Session("movie", [], [], True)
        args = {"runId": report["runId"], "key": "ios.png"}
        image = mcp.invoke("workspace_evidence", args)
        self.assertEqual(image["content"][1]["mimeType"], "image/png")
        self.assertFalse(image["structuredContent"]["current"])
        self.raises("INVALID_ARGUMENT", mcp.invoke, "workspace_evidence", {**args, "key": "ios.mp4"})

    def test_staged_source_drift_and_changed_movies_do_not_publish_success(self):
        app = self.stage / "source/ios/simharbor.json"

        def drift(*args, **kwargs):
            app.write_text("edited")
            return self.report()

        with patch.object(lab_verify, "verify", side_effect=drift):
            self.raises("WORKSPACE_DIVERGED", lab_snapshot.verify, self.job, Mock())
        self.assertEqual(self.branch.runs()["runs"][0]["phase"], "blocked")
        app.write_text("{}")
        report = self.report()
        report["platforms"]["ios"]["sha256"] = "0" * 64
        with patch.object(lab_verify, "verify", return_value=report):
            self.raises("DOCUMENT_CHANGED", lab_snapshot.verify, self.job, Mock())
        self.assertTrue(all(r["phase"] == "blocked" for r in self.branch.runs()["runs"]))

    def test_offline_review_needs_both_verified_exports_and_never_reads_live_source(self):
        def verify(client, observations):
            report = self.report()
            source = self.stage / "worker/runs" / ("cutleaf-" + report["evidenceId"])
            entry = report["platforms"]["ios"]
            entry.update(
                passed=True, assertions=1, checks={"media": True}, touchrig={"inspection": {"screen": True}}
            )
            report["platforms"]["android"] = dict(entry)
            for name in ("Cutleaf.mp4", "render.png"):
                (mkdir(source / "android") / name).write_bytes((source / "ios" / name).read_bytes())
            observations.update(ios={"seq": 3}, android={"seq": 4})
            return report

        with patch.object(lab_verify, "verify", side_effect=verify):
            run = lab_snapshot.verify(self.job, Mock())
        lab_snapshot.release(self.job)
        self.branch.commit(self.base, {"Media/Coast.mp4": "later asset"})
        out = self.root / "Review"
        result = lab_snapshot.review(self.branch, run["runId"], out)
        self.assertFalse(result["current"])
        self.assertEqual((out / "Coast.mp4").read_bytes(), b"fixture")
        self.assertEqual((out / "android.mp4").read_bytes(), b"mp4")
        page = (out / "index.html").read_text()
        self.assertIn(self.base, page)
        self.assertNotIn(str(self.root), page)
        self.raises("ALREADY_EXISTS", lab_snapshot.review, self.branch, run["runId"], out)
        with workspace_store.connect(write=True) as db:
            db.execute(
                "UPDATE objects SET body=? WHERE digest=?", (b"damaged", run["artifacts"]["ios.mp4"]["sha256"])
            )
        self.raises("CORRUPT_OBJECT", lab_snapshot.review, self.branch, run["runId"], self.root / "invalid")
        self.assertFalse((self.root / "invalid").exists())

    def test_no_movie_is_read_from_a_failed_suite(self):
        report = self.report()
        report["phase"] = "failed"
        report["platforms"]["ios"] = {"phase": "failed", "error": "ASSERTION_FAILED"}
        with patch.object(lab_verify, "verify", return_value=report):
            result = lab_snapshot.verify(self.job, Mock())
        self.assertEqual(result["phase"], "failed")
        self.assertNotIn("ios.mp4", result["artifacts"])
        self.raises("INVALID_ARGUMENT", lab_snapshot.review, self.branch, result["runId"], self.root / "invalid")
        rev, _ = self.branch.evidence(result["runId"], "ios.png")
        self.assertEqual(rev, self.base)
        self.raises(
            "INVALID_ARGUMENT", lab_snapshot.collect, self.stage, {**report, "evidenceId": "../wrong"}, {}
        )
