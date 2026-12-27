"""Exercise the CLI against independent temporary local and coordinator databases."""

import hashlib
import io
import os
import stat
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from simharbor import (
    cloud_access,
    cloud_cli,
    cloud_inspect,
    cloud_queue,
    cloud_runners,
    cloud_server,
    cloud_store,
)
from simharbor import workspace_store as local
from simharbor.cloud_client import Client, load_profile, write_profile
from simharbor.cloud_dispatch import dispatch
from simharbor.common import encode, parse_json
from tests.base import Case


class CloudCliTests(Case):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.umask, os.umask(0o077))
        self.owner = self.root / "owner"
        self.secret = cloud_access.token()
        self.url = "https://coordinator.invalid"
        write_profile(self.owner, {"url": self.url, "token": self.secret})
        with self.remote():
            cloud_server.initialize(self.secret)

        def request(client, path, body, *, binary=False):
            # Keep the real client, dispatcher, checksums, grants and scheduler.
            with self.remote():
                policy = cloud_access.authenticate(client.profile["token"])
                if path.startswith("/v1/objects/"):
                    cloud_access.allow(policy["role"] == "owner")
                    return cloud_store.store_object(path.rsplit("/", 1)[1], body)
                self.assertEqual(path, "/v1/rpc")
                return dispatch(policy, parse_json(body))

        transport = patch.object(Client, "request", request)
        transport.start()
        self.addCleanup(transport.stop)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "app").write_bytes(b"original\r\n")
        (self.project / "tool").write_bytes(b"\x00\xff")
        (self.project / "tool").chmod(0o700)
        self.initial = local.initialize("local", self.project)["revision"]
        self.base = self.cli("push", "app", "--workspace", "local")["revision"]

    def remote(self):
        return patch.dict(os.environ, SIMHARBOR_HOME=str(self.root / "coordinator"))

    def cli(self, *args, profile=None, error=None, status=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cloud_cli.main(["--profile", str(profile or self.owner), *map(str, args)])
        self.assertNotIn(self.secret, out.getvalue() + err.getvalue())
        self.assertEqual(err.getvalue(), "")
        response = parse_json(out.getvalue())
        self.assertNotIn("token", response.get("data", {}))
        self.assertEqual(response["ok"], error is None, response)
        if status is not None:
            self.assertEqual(code, status)
        if error:
            self.assertNotEqual(code, 0)
            self.assertEqual(response["error"]["code"], error, response)
            return response["error"]
        self.assertEqual(code, status or 0)
        return response["data"]

    def submit(self, key, **extra):
        args = [item for k, v in extra.items() for item in ("--" + k, v)]
        return self.cli("submit", "app", "--at", self.base, "--request-id", key, *args)["jobId"]

    def test_pinned_workspace_round_trip_with_divergent_heads(self):
        source = local.Workspace("local")
        edit = source.commit(self.initial, {"app": "changed", "extra": "added"})["revision"]
        source.commit(edit, {"app": "not published"})
        result = self.cli("push", "app", "--workspace", "local", "--at", edit, "--base", self.base)
        self.assertEqual(
            (result["localRevision"], result["uploadedObjects"], result["reusedObjects"]), (edit, 2, 1)
        )
        remote = result["revision"]
        self.assertEqual(self.cli("read", "app", "app")["text"], "changed")
        self.cli("push", "app", "--workspace", "local", "--base", self.base, error="STALE_WORKSPACE")
        self.cli("pull", "app", "--workspace", "local", error="ALREADY_EXISTS")
        self.assertEqual(source.read("app")["text"], "not published")
        old = self.cli("pull", "app", "--workspace", "old", "--at", self.base)
        self.assertEqual(old["remoteRevision"], self.base)
        self.assertEqual(local.Workspace("old").read("app")["text"], "original\r\n")
        result = self.cli("pull", "app", "--workspace", "copy")
        self.assertEqual(result["remoteRevision"], remote)
        self.assertNotEqual(result["revision"], remote)
        with local.connect() as db:
            _, files = local.Workspace("copy").view(db)
            self.assertEqual(files, source.view(db, edit)[1])
            self.assertTrue(files["tool"][2])
            self.assertEqual(local.get(db, files["tool"]), b"\x00\xff")

    def test_grant_is_private_and_editing_profile_does_not_elevate(self):
        dest = self.root / "read-only"
        issue = ("grant", "app", "--agent", "reader", "--read", "app", "--out", dest)
        public = self.cli(*issue)
        record = load_profile(dest)
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o600)
        self.assertEqual(public["grantId"], record["grantId"])
        self.assertNotIn(record["token"], encode(public))
        self.assertNotIn(self.url, encode(public))
        self.cli(*issue, error="INVALID_ARGUMENT")
        self.assertEqual(load_profile(dest), record)
        write_profile(dest, {**record, "role": "owner", "edit": ["app"], "check": True}, exclusive=False)
        self.assertEqual(self.cli("whoami", profile=dest)["role"], "agent")
        self.cli(
            "write", "app", "app", "--base", self.base, "--text", "wrong", profile=dest, error="ACCESS_DENIED"
        )
        self.cli("submit", "app", "--at", self.base, profile=dest, error="ACCESS_DENIED")
        self.cli("grants", profile=dest, error="ACCESS_DENIED")
        self.assertEqual(self.cli("status", profile=dest)["revision"], self.base)
        self.cli("revoke", record["grantId"])
        self.cli("whoami", profile=dest, error="AUTH_FAILED")

    def test_pool_grant_prioritizes_approved_work_and_requires_pin(self):
        profile = self.root / "pool"
        options = ["--worker", "pool", "--out", profile, "--kind", "inspect", "--name", "app"]
        self.cli("grant-worker", *options, error="INVALID_ARGUMENT")
        self.cli("grant-worker", *options, "--at", self.base)
        first = self.submit("first")
        other = self.submit("next", priority=10)
        self.cli("write", "app", "app", "--text", "next", "--base", self.base)
        later = self.cli("status", "app")["revision"]
        decoy = self.cli("submit", "app", "--at", later, "--priority", "50")["jobId"]
        for expected in (other, first):
            result = self.cli("worker", "--once", profile=profile)
            self.assertEqual(result["job"]["jobId"], expected)
        self.assertIsNone(self.cli("worker", "--once", profile=profile)["job"])
        self.assertEqual(self.cli("job", decoy)["phase"], "queued")

    def test_mcp_connection_uses_the_profile_filename_without_secrets(self):
        profile = self.root / "editor"
        self.cli("grant", "app", "--agent", "editor", "--edit", "app", "--out", profile)
        with redirect_stdout(io.StringIO()) as out:
            status = cloud_cli.main(["--profile", str(profile), "connect"])
        self.assertEqual(status, 0)
        self.assertNotIn(load_profile(profile)["token"], out.getvalue())
        config = parse_json(out.getvalue())["mcpServers"]["simharbor-workspace"]
        self.assertTrue(config["command"].endswith("/scripts/cloud"))
        self.assertEqual(config["args"], ["--profile", str(profile), "mcp"])
        self.cli("connect", error="INVALID_ARGUMENT")

    def test_failed_profile_publication_revokes_grant(self):
        dest = self.root / "missing"
        with patch.object(cloud_cli, "write_profile", side_effect=OSError("unavailable")):
            self.cli(
                "grant", "app", "--agent", "user", "--read", "app", "--out", dest, error="IO_ERROR", status=4
            )
        self.assertFalse(dest.exists())
        grants = self.cli("grants")["grants"]
        self.assertEqual([g["revoked"] for g in grants], [True])

    def test_work_claims_only_the_requested_job_and_revokes_the_temporary_worker(self):
        earlier = self.submit("first", priority=5)
        spec = {"kind": "inspect", "checks": [{"path": "app", "contains": "absent"}]}
        selected = self.submit("selected", spec=encode(spec))
        with patch.object(
            cloud_runners, "run", side_effect=lambda root, checks, job: cloud_inspect.inspect(root, checks)
        ) as run:
            self.cli("work", selected, "--at", "0" * 32, error="INVALID_ARGUMENT")
            run.assert_not_called()
            job = self.cli("work", selected, "--at", self.base, "--worker", "single", status=1)
            run.assert_called_once()
            self.assertEqual(
                run.call_args.args[2], {"jobId": selected, "attempt": 1, "name": "app", "revision": self.base}
            )
            self.cli("work", selected, error="INVALID_ARGUMENT")
        self.assertEqual((job["jobId"], job["phase"]), (selected, "failed"))
        self.assertNotIn("lease", job)
        self.assertEqual(self.cli("job", earlier)["phase"], "queued")
        (grant,) = self.cli("grants")["grants"]
        self.assertEqual((grant["jobId"], grant["at"], grant["revoked"]), (selected, self.base, True))
        self.assertEqual(self.cli("wait", selected, "--timeout", 0, status=1), job)

    def test_worker_with_modified_scope_stops_before_claim(self):
        other = self.submit("other")
        selected = self.submit("selected")
        dest = self.root / "worker"
        public = self.cli("grant-worker", selected, "--worker", "once", "--out", dest)
        worker = load_profile(dest)
        self.assertNotIn(worker["token"], encode(public))
        self.assertEqual(worker["jobId"], selected)
        write_profile(dest, {**worker, "jobId": other}, exclusive=False)
        with patch.object(cloud_runners, "run") as run:
            self.cli("worker", "--once", profile=dest, error="INVALID_ARGUMENT")
            run.assert_not_called()
        self.assertEqual(self.cli("job", other)["attempt"], 0)
        self.assertEqual(self.cli("job", selected)["attempt"], 0)

    def evidence(self, *, invalid=None):
        # Opaque fixture bytes exercise transport and receipt binding, never a media verdict.
        key = self.submit("pair", spec=encode({"kind": "cutleaf"}))
        artifacts = {"touchrig.json": b'{"ios":{"seq":1},"android":{"seq":1}}'}
        report = {"phase": "verified", "profile": "xcode", "platforms": {}}
        for platform in ("ios", "android"):
            video = platform.encode()
            artifacts[platform + ".mp4"] = video
            artifacts[platform + ".png"] = b"\x89PNG\r\n\x1a\n"
            report["platforms"][platform] = {
                "phase": "verified",
                "passed": True,
                "sha256": hashlib.sha256(video).hexdigest(),
                "assertions": 1,
                "checks": {"duration": True},
                "download": {"verified": True, "bytes": len(video)},
                "touchrig": {
                    "seq": 1,
                    "fresh": True,
                    "matchesEdit": True,
                    "inspection": dict.fromkeys(
                        ("process", "screen", "storage", "database", "network", "push"), True
                    ),
                },
            }
        accepted = dict(report, workspace="app", revision=self.base, jobId=key, attempt=1)
        artifacts["acceptance.json"] = encode(accepted).encode()
        with self.remote():
            claim = cloud_queue.claim("fixture", ["cutleaf"], job_id=key)["job"]
            if invalid:
                for change in invalid:
                    altered = {**artifacts, "acceptance.json": encode({**accepted, **change}).encode()}
                    self.raises(
                        "INVALID_ARGUMENT", cloud_queue.finish, "fixture", key, claim["lease"], report, altered
                    )
                    self.assertEqual(cloud_queue.get(key)["phase"], "running")
            cloud_queue.finish("fixture", key, claim["lease"], dict(report, elapsedMs=50), artifacts)
        return key

    def test_review_preserves_historical_revision_and_refuses_corrupt_media(self):
        key = self.evidence()
        self.cli("write", "app", "app", "--base", self.base, "--text", "new")
        target = self.root / "viewer"
        info = self.cli("review", key, "--out", target)
        self.assertFalse(info["current"])
        self.assertEqual(info["revision"], self.base)
        self.assertIn(self.base, (target / "index.html").read_text())
        self.assertEqual((target / "ios.mp4").read_bytes(), b"ios")
        with self.remote(), local.connect(write=True) as db:
            db.execute("UPDATE objects SET body=? WHERE digest=?", (b"bad", hashlib.sha256(b"ios").hexdigest()))
        bad = self.root / "bad"
        self.cli("review", key, "--out", bad, error="CORRUPT_OBJECT")
        self.assertFalse(bad.exists())

    def test_coordinator_rejects_wrong_identity_before_publishing(self):
        self.evidence(
            invalid=[{"workspace": "foreign"}, {"revision": "a" * 32}, {"jobId": "f" * 32}, {"attempt": 2}]
        )

    def test_review_rejects_a_receipt_for_another_attempt_before_publication(self):
        key = self.evidence()
        dest = self.root / "bad"
        get = Client.artifact

        def replay(client, job, path):
            data = get(client, job, path)
            return encode(dict(parse_json(data), attempt=2)).encode() if path == "acceptance.json" else data

        with patch.object(Client, "artifact", replay):
            self.cli("review", key, "--out", dest, error="INVALID_ARGUMENT")
        self.assertFalse(dest.exists())

    def test_review_rejects_incomplete_evidence_before_rendering(self):
        key = self.evidence()
        dest = self.root / "incomplete"
        get = Client.artifact
        with patch.object(
            Client,
            "artifact",
            lambda client, job, path: b"{}" if path == "touchrig.json" else get(client, job, path),
        ):
            self.cli("review", key, "--out", dest, error="INVALID_ARGUMENT")
        self.assertFalse(dest.exists())
