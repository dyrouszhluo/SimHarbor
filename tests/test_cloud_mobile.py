"""Exercise real snapshot, receipt and cleanup code without launching a lab."""

import hashlib
import json
import os
import shutil
import socket
import subprocess
import uuid
from unittest.mock import Mock, patch

from simharbor import cloud_jobs, cloud_mobile, lab, lab_snapshot, lab_verify, workspace_store
from simharbor.common import home, mkdir, write_json
from tests.base import Case


class MobileWorker(Case):
    def setUp(self):
        super().setUp()
        self.original = home()
        self.other_lab = {"run": uuid.uuid4().hex, "root": str(lab.ROOT)}
        write_json(lab.directory() / "state.json", self.other_lab)
        self.job = {"name": "movie", "revision": "a" * 32, "jobId": "b" * 32, "attempt": 2}
        self.spec = {"kind": "cutleaf", "profile": "xcode", "transfer": True}
        self.project = mkdir(self.root / "checkout")
        mkdir(self.project / "ios/Resources").joinpath("Coast.mp4").write_bytes(b"fixture")
        (self.project / "ios/simharbor.json").write_text("{}")
        mkdir(self.project / "android/app").joinpath("build.gradle").write_text("")
        mkdir(self.project / "Media").joinpath("Coast.mp4").write_bytes(b"fixture")
        self.verdict = "verified"
        self.launch = self.start_patch(patch.object(lab.subprocess, "Popen", side_effect=self.spawn))
        self.stop = self.start_patch(patch.object(lab.subprocess, "run"))
        self.start_patch(patch.object(lab, "process", return_value="mock session"))
        self.start_patch(patch.object(lab, "running", return_value=False))
        self.ready = self.start_patch(
            patch.object(lab, "probe", return_value={"phase": "ready", "android": True, "acceptance": True})
        )
        self.suite = self.start_patch(patch.object(lab_verify, "verify", side_effect=self.accept))
        self.start_patch(patch.dict(os.environ, SIMHARBOR_ENGINE_HOME=str(self.original)))

    def start_patch(self, mock):
        value = mock.start()
        self.addCleanup(mock.stop)
        return value

    def spawn(self, command, **kwargs):
        self.private = home()
        self.assertNotEqual(home(), self.original)
        self.assertEqual(kwargs["env"]["SIMHARBOR_ENGINE_HOME"], str(self.original))
        self.assertEqual(kwargs["env"]["SIMHARBOR_HOME"], str(self.private))
        self.assertEqual(command[:2], [lab.ROOT / "scripts/isolated", "cutleaf"])
        self.assertIn("--touchrig", command)
        self.assertNotIn("--ios-only", command)
        self.snapshot_id = command[command.index("--snapshot-id") + 1]
        self.port = int(command[command.index("--port") + 1])
        kwargs["stdout"].write(f"http://127.0.0.1:{self.port}/#private-token\n".encode())
        return Mock(pid=999999)

    def accept(self, client, *, observations, **options):
        self.assertTrue(callable(options.pop("before_ios_import")))
        self.assertEqual(options, {"android": True, "inspect": True, "transfer": True})
        self.assertEqual(client.port, self.port)
        ref = {"name": "movie", "revision": self.job["revision"]}
        stage = lab_snapshot.owned(self.snapshot_id, ref)
        self.assertEqual(workspace_store.Workspace("movie").status()["revision"], ref["revision"])
        evidence = uuid.uuid4().hex
        targets = {}
        for platform in ("ios", "android"):
            files = mkdir(stage / "worker/runs" / ("cutleaf-" + evidence) / platform)
            (files / "render.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            if self.verdict != "verified":
                targets[platform] = {"phase": self.verdict, "error": "EDIT_STATE_CHANGED"}
                continue
            movie = platform.encode()
            (files / "Cutleaf.mp4").write_bytes(movie)
            observations[platform] = {"seq": 10}
            targets[platform] = {
                "phase": "verified",
                "passed": True,
                "download": {"verified": True, "bytes": len(movie)},
                "assertions": 1,
                "checks": {"h264": True},
                "touchrig": {
                    "seq": 10,
                    "fresh": True,
                    "matchesEdit": True,
                    "inspection": dict.fromkeys(
                        ("process", "screen", "storage", "database", "network", "push"), True
                    ),
                },
                "transfer": {
                    "destination": "ios" if platform == "android" else "android",
                    "replayVerified": True,
                },
                "sha256": hashlib.sha256(movie).hexdigest(),
            }
        return {"phase": self.verdict, "platforms": targets, "evidenceId": evidence}

    def assert_released(self):
        self.assertEqual(home(), self.original)
        self.assertEqual(lab.config(), self.other_lab)
        self.assertFalse(self.private.exists())
        self.assertEqual(
            self.stop.call_args.args[0],
            [lab.ROOT / "scripts/cutleaf", "--stop", "--profile", "xcode", "--snapshot-id", self.snapshot_id],
        )

    def test_same_revision_from_import_through_export(self):
        report, artifacts = cloud_mobile.verify(self.project, self.spec, self.job)
        self.assert_released()
        self.assertEqual(report["phase"], "verified")
        self.assertEqual(set(artifacts), set(cloud_jobs.PROOFS))
        self.assertEqual(artifacts["android.mp4"], b"android")
        self.assertEqual(artifacts["ios.mp4"], b"ios")
        self.assertEqual(set(json.loads(artifacts["touchrig.json"])), {"ios", "android"})
        self.assertEqual(
            json.loads(artifacts["acceptance.json"]),
            {
                **report,
                "workspace": "movie",
                "jobId": self.job["jobId"],
                "revision": self.job["revision"],
                "attempt": 2,
            },
        )
        self.assertNotIn("private-token", str((report, artifacts)))
        self.assertNotIn(str(self.private), str((report, artifacts)))
        self.assertFalse(set(self.job).intersection(report))
        cloud_jobs.validate_result(self.spec, report, artifacts)

    def test_transfer_block_retains_both_downloads_without_approving_the_job(self):
        def interrupted(*args, **options):
            report = self.accept(*args, **options)
            del report["platforms"]["android"]["transfer"]
            return dict(report, phase="blocked", error="MEDIA_UNCONFIRMED", platform="android")

        self.suite.side_effect = interrupted
        report, artifacts = cloud_mobile.verify(self.project, self.spec, self.job)
        self.assert_released()
        self.assertEqual(set(artifacts), set(cloud_jobs.PROOFS))
        self.assertEqual(report["phase"], "blocked")
        self.assertEqual(json.loads(artifacts["acceptance.json"])["error"], "MEDIA_UNCONFIRMED")
        cloud_jobs.validate_result(self.spec, report, artifacts, job=self.job)
        self.raises(
            "INVALID_ARGUMENT", cloud_jobs.validate_result, self.spec, dict(report, phase="verified"), artifacts
        )
        self.raises("INVALID_ARGUMENT", cloud_jobs.validate_result, self.spec, report, {"ios.mp4": b"ios"})
        self.raises(
            "INVALID_ARGUMENT",
            cloud_jobs.validate_result,
            self.spec,
            report,
            dict(artifacts, **{"ios.mp4": b"bad"}),
        )

    def test_unconfirmed_replay_or_wrong_destination_cannot_verify(self):
        report, artifacts = cloud_mobile.verify(self.project, self.spec, self.job)
        for attr, value in (("destination", "android"), ("replayVerified", False)):
            with patch.dict(report["platforms"]["android"]["transfer"], {attr: value}):
                self.raises("INVALID_ARGUMENT", cloud_jobs.validate_result, self.spec, report, artifacts)

    def test_prepare_photos_only_on_matching_disposable_device(self):
        def accept(*args, **kwargs):
            prepare = kwargs["before_ios_import"]
            target = {"udid": "owned"}
            with (
                patch.object(cloud_mobile.devices, "load", return_value=target) as load,
                patch.object(cloud_mobile.devices, "verify", side_effect=["Shutdown", "Booted", "Missing"]),
                patch.object(cloud_mobile.session, "manage") as stop,
                patch.object(cloud_mobile.devices, "boot") as boot,
                patch.object(cloud_mobile.devices, "sim") as sim,
            ):
                prepare()
                load.assert_called_once_with("cutleaf-xcode", expected=self.snapshot_id)
                stop.assert_called_once_with("cutleaf-xcode", "stop", identity=self.snapshot_id)
                boot.assert_called_once_with(target)
                sim.assert_called_once_with("launch", "owned", "com.apple.mobileslideshow", timeout=90)
                self.assertEqual(home(), self.private)
                self.raises("INVALID_ARGUMENT", prepare)
                self.assertEqual(sim.call_count, 1)
                self.assertEqual(boot.call_count, 1)
            return self.accept(*args, **kwargs)

        self.suite.side_effect = accept
        cloud_mobile.verify(self.project, self.spec, self.job)
        self.assert_released()

    def test_failed_and_blocked_preserve_diagnostics_without_claiming_proof(self):
        for self.verdict in ("failed", "blocked"):
            report, artifacts = cloud_mobile.verify(self.project, self.spec, self.job)
            self.assert_released()
            self.assertEqual(report["phase"], self.verdict)
            self.assertEqual(report["platforms"]["ios"]["error"], "EDIT_STATE_CHANGED")
            self.assertNotIn("ios.mp4", artifacts)
            if self.verdict == "blocked":
                self.assertEqual(report["error"], "EDIT_STATE_CHANGED")
                self.assertFalse(artifacts)
            else:
                self.assertIn("acceptance.json", artifacts)
            cloud_jobs.validate_result(self.spec, report, artifacts)

    def test_startup_and_verification_failures_still_release_owned_devices(self):
        self.ready.return_value["phase"] = "stopped"
        self.raises("LAB_START", cloud_mobile.verify, self.project, self.spec, self.job)
        self.assert_released()
        self.suite.assert_not_called()
        self.ready.return_value["phase"] = "ready"
        self.suite.side_effect = OSError("private path")
        with self.assertRaises(OSError):
            cloud_mobile.verify(self.project, self.spec, self.job)
        self.assert_released()

    def test_direct_worker_retains_its_engine_and_returns_only_safe_launcher_codes(self):
        del os.environ["SIMHARBOR_ENGINE_HOME"]

        def fail(*args):
            write_json(lab.directory() / "launcher.log", {"error": {"code": "ANDROID_TOOLS", "log": "/secret"}})
            return {"phase": "stopped"}

        self.ready.side_effect = fail
        error = self.raises("ANDROID_TOOLS", cloud_mobile.verify, self.project, self.spec, self.job)
        self.assertNotIn("secret", str(error.public()))
        self.assertNotIn("SIMHARBOR_ENGINE_HOME", os.environ)
        self.assert_released()

    def test_cannot_publish_evidence_from_another_revision(self):
        run = lab.run

        def wrong_revision(args):
            return {**run(args), "revision": "f" * 32}

        with patch.object(lab, "run", side_effect=wrong_revision):
            self.raises("INVALID_ARGUMENT", cloud_mobile.verify, self.project, self.spec, self.job)
        self.assert_released()

    def test_invalid_project_never_touches_an_existing_lab(self):
        (self.project / "ios/simharbor.json").unlink()
        self.raises("INVALID_ARGUMENT", cloud_mobile.verify, self.project, self.spec, self.job)
        self.launch.assert_not_called()
        self.stop.assert_not_called()
        self.assertEqual(home(), self.original)
        self.assertEqual(lab.config(), self.other_lab)

    def test_failed_cleanup_blocks_publication_and_preserves_ownership_for_recovery(self):
        self.stop.side_effect = subprocess.CalledProcessError(3, "stop")
        with patch("time.sleep"):
            self.raises("STOP_INCOMPLETE", cloud_mobile.verify, self.project, self.spec, self.job)
        self.addCleanup(shutil.rmtree, self.private)
        self.assertEqual(self.stop.call_count, 2)
        self.assertEqual(lab.config(), self.other_lab)
        marker = self.private / "lab" / ("snapshot-" + self.snapshot_id) / "owner.json"
        self.assertEqual(json.loads(marker.read_bytes())["run"], self.snapshot_id)

    def test_stop_retries_and_ports_are_independently_reserved(self):
        self.stop.side_effect = [subprocess.CalledProcessError(3, "stop"), None]
        with patch("time.sleep"):
            cloud_mobile.verify(self.project, self.spec, self.job)
        self.assertEqual(self.stop.call_count, 2)
        self.assert_released()
        with cloud_mobile._port() as a, cloud_mobile._port() as b:
            self.assertNotEqual(a, b)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe, self.assertRaises(OSError):
                probe.bind(("127.0.0.1", a))
