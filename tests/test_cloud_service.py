"""Exercise real loopback HTTP rather than substituting the RPC dispatcher."""

import hashlib
import http.client
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from simharbor import cloud_access, cloud_server, cloud_worker
from simharbor.cloud_client import Client, endpoint, load_profile, write_profile
from simharbor.common import encode, parse_json
from simharbor.errors import Failure
from tests.base import Case

A = "Sources/App.swift"
B = "Sources/Model.swift"
CHECK = {"kind": "inspect", "checks": [{"path": A, "contains": "main"}]}


class Service(Case):
    def setUp(self):
        super().setUp()
        self.key = cloud_access.token()
        cloud_server.initialize(self.key)
        self.service = cloud_server.Server(("127.0.0.1", 0))
        self.thread = threading.Thread(target=self.service.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.url = "http://127.0.0.1:" + str(self.service.server_port)
        self.client = Client({"token": self.key, "url": self.url, "role": "owner"})
        self.call = self.client.call
        self.tree = [(A, b"main", False), (B, b"other", False), ("Tool", b"main", True)]
        self.base = self.client.publish("app", self.tree)["revision"]

    def stop(self):
        self.service.shutdown()
        self.thread.join()
        self.service.server_close()

    def agent(self, name="app", check=True):
        policy = self.call("grant.agent", name=name, agent="author", read=[], edit=[A], check=check)
        return Client(dict(policy, url=self.url))

    def worker(self, **options):
        grant = self.call("grant.worker", worker="user", kinds=["inspect"], **options)
        return Client(dict(grant, url=self.url))

    def submit(self, client, request_id="test"):
        return client.call("job.submit", name="app", at=self.base, spec=CHECK, requestId=request_id)["jobId"]

    def test_revoked_workers_disappear_from_online_state_without_losing_history(self):
        first = self.worker()
        self.assertIsNone(first.call("worker.claim")["job"])

        def current():
            (row,) = self.call("workers")["workers"]
            self.assertNotIn("grant", encode(row))
            self.assertEqual(row["worker"], "user")
            return row["online"]

        self.assertTrue(current())
        self.call("grant.revoke", grantId=first.profile["grantId"])
        second = self.worker()
        self.assertFalse(current())
        self.assertIsNone(second.call("worker.claim")["job"])
        self.assertTrue(current())
        with patch("simharbor.cloud_queue.time", return_value=time.time() + 11):
            self.assertFalse(current())

    def test_active_job_is_preserved_even_if_the_worker_loses_access(self):
        key = self.submit(self.client)
        worker = self.worker()
        self.assertEqual(worker.call("worker.claim")["job"]["jobId"], key)
        with patch("simharbor.cloud_queue.time", return_value=time.time() + 11):
            self.assertTrue(self.call("workers")["workers"][0]["online"])
        self.call("grant.revoke", grantId=worker.profile["grantId"])
        (row,) = self.call("workers")["workers"]
        self.assertFalse(row["online"])
        self.assertEqual(row["jobId"], key)

    def test_sync_incremental_mode_and_atomic_checkout(self):
        report = self.client.publish("copy", self.tree)
        self.assertEqual((report["uploadedBytes"], report["reusedObjects"]), (0, 2))
        self.assertEqual(len(self.call("workspace.list")["workspaces"]), 2)
        updated = self.client.publish("app", self.tree + [("nested/model", b"\0bin", False)], base=self.base)
        self.assertEqual((updated["uploadedBytes"], updated["uploadedObjects"]), (4, 1))
        dest = self.root / "checkout"
        result = self.client.checkout("app", dest)
        self.assertEqual(result["revision"], updated["revision"])
        self.assertTrue(os.access(dest / "Tool", os.X_OK))
        self.assertFalse(os.access(dest / A, os.X_OK))
        self.assertEqual((dest / "nested/model").read_bytes(), b"\0bin")
        self.raises("ALREADY_EXISTS", self.client.checkout, "app", dest)
        self.raises("STALE_WORKSPACE", self.client.publish, "app", self.tree, base=self.base)
        with patch.object(self.client, "get_blob", side_effect=Failure("CORRUPT_OBJECT", "bad")):
            self.raises("CORRUPT_OBJECT", self.client.checkout, "app", self.root / "incomplete")
        self.assertFalse((self.root / "incomplete").exists())

    def test_concurrent_stale_write_and_fork(self):
        self.call("workspace.fork", name="app", at=self.base, destination="feature")
        editor = self.agent("feature")
        barrier = threading.Barrier(2)

        def edit(value):
            barrier.wait(5)
            try:
                return editor.call("workspace.commit", name="feature", base=self.base, changes={A: value})
            except Failure as exc:
                return exc.code

        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(edit, ("one", "two")))
        self.assertEqual(answers.count("STALE_WORKSPACE"), 1)
        winner = next(a["revision"] for a in answers if type(a) is dict)
        self.assertEqual(self.call("workspace.status", name="app")["revision"], self.base)
        args = {"name": "app", "source": "feature", "base": self.base, "at": winner}
        self.assertEqual(self.call("workspace.merge", **args, preview=True)["paths"], [A])
        self.assertTrue(self.call("workspace.merge", **args)["merged"])
        self.assertIn(self.call("workspace.read", name="app", path=A)["text"], ["one", "two"])

    def test_grants_remain_scoped_even_through_raw_rpc(self):
        agent = self.agent()
        self.assertNotIn("token", agent.call("auth.me"))
        self.assertNotIn(self.key, encode(self.call("grant.list")))
        self.assertEqual(set(agent.call("workspace.status", name="app")), {"name", "revision"})
        digest = hashlib.sha256(b"other").hexdigest()
        for op, args in [
            ("workspace.status", {"name": "other"}),
            ("workspace.read", {"name": "app", "path": B}),
            ("workspace.diff", {"name": "app", "path": B}),
            ("workspace.manifest", {"name": "app"}),
            ("workspace.object", {"name": "app", "at": self.base, "digest": digest}),
            ("workspace.history", {"name": "app"}),
            ("workspace.commit", {"name": "app", "base": self.base, "changes": {A: "X", B: "x"}}),
            ("workspace.merge", {}),
            ("grant.list", {}),
            ("workers", {}),
            ("worker.claim", {}),
        ]:
            self.raises("ACCESS_DENIED", agent.call, op, **args)
        self.raises("ACCESS_DENIED", agent.put_blob, digest, b"other")
        self.assertEqual(self.call("workspace.status", name="app")["revision"], self.base)
        self.raises("INVALID_ARGUMENT", agent.call, "workspace.diff", name="app", path=A, base=False)
        self.call("grant.revoke", grantId=agent.profile["grantId"])
        self.raises("AUTH_FAILED", agent.call, "auth.me")

    def test_job_scope_pin_and_artifact_integrity(self):
        editor, other = self.agent(), self.agent()
        job_id = self.submit(editor)
        self.assertNotEqual(job_id, self.submit(other))
        for method in ("job.get", "job.result", "job.events", "job.cancel", "job.artifact"):
            self.raises("ACCESS_DENIED", other.call, method, jobId=job_id)
        self.raises("ACCESS_DENIED", editor.call, "job.spec", jobId=job_id)
        for extra in (
            {"priority": 1},
            {"actor": "owner"},
            {"spec": {"kind": "exec", "argv": ["true"]}},
            {"spec": {"kind": "inspect", "checks": [{"path": B}]}},
        ):
            args = {"name": "app", "at": self.base, "spec": CHECK, "requestId": "wrong"}
            args.update(extra)
            self.raises("ACCESS_DENIED", editor.call, "job.submit", **args)
        self.raises("ACCESS_DENIED", self.submit, self.agent(check=False))
        editor.call("workspace.edit", name="app", path=A, base=self.base, before="main", after="new")
        self.assertEqual(job_id, self.submit(editor))
        worker = self.worker(name="app", at=self.base, job_id=job_id)
        completed = cloud_worker.run(worker, once=True)["job"]
        self.assertEqual((completed["phase"], completed["current"]), ("completed", False))
        self.assertIsNone(worker.call("worker.claim")["job"])
        self.assertEqual(len(editor.call("job.list")["jobs"]), 1)
        self.assertTrue(parse_json(editor.artifact(job_id, "report.json"))["results"][0]["passed"])
        self.assertEqual(editor.wait(job_id, timeout=0), completed)
        self.assertNotIn("lease", completed)

    def test_worker_only_reads_assigned_revision_during_live_lease(self):
        self.submit(self.client)
        worker = self.worker()
        self.raises("ACCESS_DENIED", worker.call, "worker.claim", worker="other")
        self.raises("ACCESS_DENIED", worker.call, "workspace.read", name="app", path=A)
        self.raises("ACCESS_DENIED", worker.call, "job.list")
        job = worker.call("worker.claim")["job"]
        scope = {"jobId": job["jobId"], "lease": job["lease"]}
        self.assertEqual(worker.call("worker.manifest", **scope)["revision"], self.base)
        digest = hashlib.sha256(b"private").hexdigest()
        self.client.put_blob(digest, b"private")
        self.raises("OBJECT_MISSING", worker.get_blob, digest, **scope)
        self.raises("ACCESS_DENIED", worker.call, "worker.manifest", name="other", **scope)
        self.raises("INVALID_ARGUMENT", worker.call, "worker.finish", report={}, artifacts={"x": "!"}, **scope)
        self.assertGreater(worker.call("worker.heartbeat", **scope)["expires"], time.time())
        self.call("job.cancel", jobId=job["jobId"])
        self.raises("LEASE_LOST", worker.call, "worker.manifest", **scope)
        self.raises("LEASE_LOST", worker.finish, job, {"phase": "blocked", "error": "FAILED"}, {})
        self.assertEqual(self.call("job.result", jobId=job["jobId"])["artifacts"], {})

    def test_merge_requires_successful_receipts_from_that_branch_at_that_revision(self):
        self.call("workspace.fork", name="app", at=self.base, destination="right")
        wrong = self.submit(self.client)
        worker = self.worker()
        cloud_worker.run(worker, once=True)
        options = {"name": "right", "source": "app", "base": self.base}
        at = self.call("workspace.commit", name="app", base=self.base, changes={A: "main v2"})["revision"]
        good = self.call("job.submit", name="app", at=at, spec=CHECK, requestId="new")["jobId"]
        for key in (wrong, good):
            self.raises("CHECK_REQUIRED", self.call, "workspace.merge", at=at, require_job=[key], **options)
        self.assertEqual(cloud_worker.run(worker, once=True)["job"]["phase"], "completed")
        self.assertTrue(self.call("workspace.merge", at=at, require_job=[good], **options)["merged"])

    def test_upload_refuses_a_connection_profile_before_sending_objects(self):
        before = self.call("stats")
        write_profile(self.root / "original/session.json", self.agent().profile)
        self.raises("PRIVATE_PROFILE", self.client.upload, "leak", self.root / "original")
        self.assertEqual(self.call("stats"), before)

    def test_scopes_and_grant_paging(self):
        for options in ({"name": ""}, {"at": ""}, {"at": False}, {"name": "app", "at": False}):
            self.raises("INVALID_ARGUMENT", self.worker, **options)
        self.raises("INVALID_ARGUMENT", self.call, "grant.worker", worker="host", kinds=["ios"])
        first, second = self.agent(), self.agent()
        page = self.call("grant.list", limit=1)
        self.assertEqual(page["grants"][0]["grantId"], second.profile["grantId"])
        self.agent()
        tail = self.call("grant.list", limit=1, before=page["next"])
        self.assertEqual(tail["grants"][0]["grantId"], first.profile["grantId"])
        self.assertIsNone(tail["next"])
        with patch.object(cloud_access.time, "time", return_value=first.profile["expiresAt"]):
            self.raises("AUTH_FAILED", first.call, "auth.me")
        self.raises("WRONG_OWNER", cloud_server.initialize, cloud_access.token())

    def test_corrupt_uploads_and_http_boundaries(self):
        invalid = b'{"op":"auth.me","op":"stats","args":{}}'
        self.raises("INVALID_JSON", self.client.request, "/v1/rpc", invalid)
        self.raises("DIGEST_MISMATCH", self.client.request, "/v1/objects/" + "0" * 64, b"wrong")
        for headers, status in [
            ({}, 401),
            ({"Authorization": "Bearer " + self.key, "Origin": "https://example.org"}, 403),
            ({"Authorization": "Bearer " + self.key, "Content-Encoding": "gzip"}, 400),
        ]:
            conn = http.client.HTTPConnection("127.0.0.1", self.service.server_port, timeout=5)
            try:
                conn.request("POST", "/v1/rpc", b"{}", headers={"Content-Type": "application/json", **headers})
                response = conn.getresponse()
                self.assertEqual(response.status, status)
                self.assertNotIn(self.key, response.read().decode())
            finally:
                conn.close()

    def test_private_profiles_and_no_remote_cleartext(self):
        dest = self.root / "owner"
        public = write_profile(dest, self.client.profile)
        self.assertNotIn("token", public)
        self.assertEqual(load_profile(dest), self.client.profile)
        dest.chmod(0o644)
        self.raises("INVALID_ARGUMENT", load_profile, dest)
        other = self.root / "link"
        other.symlink_to(dest)
        self.raises("PROFILE_MISSING", load_profile, other)
        for url in ("http://example.org", "https://x@host", "http://127.0.0.1:3?token=x", "file:///tmp"):
            self.raises("INVALID_ARGUMENT", endpoint, url)
