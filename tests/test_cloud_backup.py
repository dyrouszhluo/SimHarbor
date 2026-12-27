"""Exercise the actual streamed format against two independent databases."""

import gzip
import hashlib
import io
import os
from unittest.mock import patch

from simharbor import cloud_access, cloud_backup, cloud_lab, cloud_queue, cloud_server, cloud_store
from simharbor import workspace_store as store
from simharbor.common import encode, parse_json
from tests.base import Case


class CloudBackup(Case):
    def setUp(self):
        super().setUp()
        self.owner = cloud_access.token()
        cloud_server.initialize(self.owner)
        self.project = self.root / "source"
        self.project.mkdir()
        (self.project / "file.txt").write_text("seed")
        (self.project / "asset").write_bytes(b"\xff" * 128)
        (self.project / "asset").chmod(0o700)
        (self.project / "private.simharbor-backup.gz").write_bytes(b"never upload")
        self.base = store.initialize("film", self.project)["revision"]
        self.assertEqual(store.Workspace("film").status()["files"], 2)
        self.agent = cloud_access.agent("film", "editor", [], ["file.txt"])["token"]

    def archive(self):
        stream = io.BytesIO()
        cloud_backup.backup(stream, self.owner)
        return stream.getvalue()

    def target(self):
        return patch.dict(os.environ, SIMHARBOR_HOME=str(self.root / "restored"))

    def test_linux_outputs_are_independent_exact_keys_on_restore(self):
        outputs = {"Report.txt": b"capital", "report.txt": b"small"}
        spec = {"kind": "exec", "argv": ["python", "-V"], "outputs": list(outputs)}
        key = cloud_queue.submit("film", self.base, spec, "reports")["jobId"]
        claim = cloud_queue.claim("guest", ["exec"])["job"]
        cloud_queue.finish("guest", key, claim["lease"], {"phase": "completed", "exitCode": 0}, outputs)
        data = self.archive()
        with self.target():
            cloud_backup.restore(io.BytesIO(data))
            for path, body in outputs.items():
                self.assertEqual(cloud_queue.artifact(key, path), body)

    def test_legacy_long_component_restores_readably_but_no_new_nonportable_writes(self):
        branch = store.Workspace("film")
        long_name = "folder/" + "é" * 128
        self.raises("INVALID_ARGUMENT", branch.commit, self.base, {long_name: "new"})
        with store.connect(write=True) as db:
            _, files = branch.view(db)
            files[long_name] = files["file.txt"]
            db.execute("UPDATE revisions SET manifest=? WHERE id=?", (encode(files), self.base))
        data = self.archive()
        with self.target():
            cloud_backup.restore(io.BytesIO(data))
            self.assertEqual(branch.read(long_name)["text"], "seed")
            self.raises("INVALID_ARGUMENT", branch.checkout, self.root / "too-long")
            self.assertFalse((self.root / "too-long").exists())

    def test_round_trip_preserves_ancestry_artifacts_and_dedup_but_rekeys_grants(self):
        branch = store.Workspace("film")
        branch.fork("ios", self.base)
        other = store.Workspace("ios")
        edit = other.commit(self.base, {"file.txt": "new"})["revision"]
        merged = cloud_store.merge("film", "ios", self.base, edit)["revision"]
        spec = {"kind": "exec", "argv": ["python", "-V"], "outputs": ["proof.txt"]}
        key = cloud_queue.submit("film", merged, spec, "version")["jobId"]
        claim = cloud_queue.claim("guest", ["exec"])["job"]
        report = {"phase": "completed", "exitCode": 0}
        cloud_queue.finish("guest", key, claim["lease"], report, {"proof.txt": b"version"})
        expected = (branch.history(), cloud_queue.outcome(key), cloud_queue.events(key))
        data = self.archive()
        plain = gzip.decompress(data)
        for secret in (self.owner, self.agent, claim["lease"]):
            self.assertNotIn(secret.encode(), plain)
            self.assertNotIn(hashlib.sha256(secret.encode()).hexdigest().encode(), plain)
        with self.target():
            stats = cloud_backup.restore(io.BytesIO(data))
            self.assertEqual(stats["counts"]["merge_parents"], 1)
            self.assertEqual(stats["requeued"], 0)
            new = cloud_access.token()
            cloud_server.initialize(new)
            self.assertEqual(cloud_access.authenticate(new)["role"], "owner")
            for secret in (self.owner, self.agent):
                self.raises("AUTH_FAILED", cloud_access.authenticate, secret)
            self.assertEqual(cloud_access.listing()["grants"], [])
            self.assertEqual((branch.history(), cloud_queue.outcome(key), cloud_queue.events(key)), expected)
            self.assertEqual(cloud_queue.artifact(key, "proof.txt"), b"version")
            self.assertEqual(cloud_queue.submit("film", merged, spec, "version")["jobId"], key)
            self.assertEqual(cloud_queue.workers()["workers"][0]["lastSeen"], 0)
            self.raises(
                "LEASE_LOST", cloud_queue.finish, "guest", key, claim["lease"], report, {"proof.txt": b"version"}
            )
            self.raises("ALREADY_EXISTS", cloud_backup.restore, io.BytesIO(data))
            stage = self.root / "copy"
            branch.checkout(stage)
            self.assertEqual((stage / "asset").read_bytes(), b"\xff" * 128)
            self.assertTrue((stage / "asset").stat().st_mode & 0o100)
            change = other.commit(edit, {"file.txt": "second"})["revision"]
            self.assertEqual(cloud_store.merge("film", "ios", merged, change)["ancestor"], edit)
            self.assertEqual(branch.read("file.txt")["text"], "second")

    def test_active_claims_lose_authority_only_on_the_recovered_copy(self):
        def submit(label, attempts):
            return cloud_queue.submit("film", self.base, {"kind": "inspect"}, label, attempts=attempts)["jobId"]

        first, final, queued = submit("retry", 2), submit("stop", 1), submit("waiting", 3)
        one = cloud_queue.claim("one", ["inspect"])["job"]
        two = cloud_queue.claim("two", ["inspect"])["job"]
        data = self.archive()
        with self.target():
            result = cloud_backup.restore(io.BytesIO(data))
            self.assertEqual((result["requeued"], result["blocked"]), (1, 1))
            self.assertEqual(cloud_queue.outcome(final)["report"]["error"], "LEASE_EXPIRED")
            self.assertEqual(cloud_queue.events(first)["events"][-1]["event"], "restored")
            self.raises("LEASE_LOST", cloud_queue.heartbeat, "one", first, one["lease"])
            self.assertEqual(cloud_queue.claim("next", ["inspect"])["job"]["jobId"], queued)
            new = cloud_queue.claim("one", ["inspect"])["job"]
            self.assertEqual((new["jobId"], new["attempt"]), (first, 2))
            self.assertNotEqual(new["lease"], one["lease"])
        for job in (one, two):
            self.assertEqual(cloud_queue.bound(job["worker"], job["jobId"], job["lease"])["phase"], "running")

    def test_invalid_archives_roll_back_every_row(self):
        data = self.archive()
        rows = [parse_json(line) for line in gzip.decompress(data).splitlines()]

        def replace(index, row):
            values = list(rows)
            values[index] = row
            return gzip.compress(b"".join((encode(value) + "\n").encode() for value in values))

        cases = [
            data[:-2],
            data + b"trailing junk",
            replace(0, {"version": 2}),
            replace(1, ["grants", *rows[1][1:]]),
            replace(1, ["objects", rows[1][1], "YQ=="]),
            replace(-1, {"counts": {}}),
        ]
        with self.target():
            for bad in cases:
                self.raises("INVALID_BACKUP", cloud_backup.restore, io.BytesIO(bad))
                self.assertEqual(cloud_store.stats()["objects"], 0)
            cloud_backup.restore(io.BytesIO(data))
            self.assertEqual(cloud_store.stats()["objects"], 2)

    def test_forbidden_export_or_corrupt_source(self):
        self.raises("ACCESS_DENIED", cloud_backup.backup, io.BytesIO(), self.agent)
        with store.connect(write=True) as db:
            db.execute("UPDATE objects SET body=?", (b"stale",))
        self.raises("CORRUPT_OBJECT", self.archive)

    def test_deployment_refuses_existing_profiles_targets_or_public_archives(self):
        home = self.root / "deployment"
        path = self.root / "backup"
        path.write_bytes(b"old")
        with patch.dict(os.environ, SIMHARBOR_CLOUD_HOME=str(home)), patch.object(cloud_lab, "engine") as engine:
            self.raises("ALREADY_EXISTS", cloud_lab.backup, path)
            path.chmod(0o644)
            with patch("simharbor.gateway.check_port"):
                self.raises("INVALID_ARGUMENT", cloud_lab.restore, path, None)
                path.chmod(0o600)
                self.raises("DIGEST_MISMATCH", cloud_lab.restore, path, None, "0" * 64)
            home.joinpath("owner.json").write_text("{}")
            self.raises("ALREADY_EXISTS", cloud_lab.restore, path, 7430)
            engine.assert_not_called()
            self.assertEqual(path.read_bytes(), b"old")
