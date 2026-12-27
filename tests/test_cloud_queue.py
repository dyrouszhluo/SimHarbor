import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from simharbor import cloud_queue as queue
from simharbor import workspace_store as store
from simharbor.common import encode
from simharbor.errors import Failure
from tests.base import Case


def parallel(count, fn):
    gate = threading.Barrier(count)

    def run(i):
        gate.wait(timeout=5)
        return fn(i)

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(run, range(count)))


REPORT = {"phase": "completed", "matched": 0, "checks": 0}
BODY = encode({**REPORT, "results": []}).encode()


def complete(job, body=BODY):
    return queue.finish(job["worker"], job["jobId"], job["lease"], REPORT, {"report.json": body})


class CloudQueueTests(Case):
    def setUp(self):
        super().setUp()
        queue.init()
        self.branch = store.Workspace("demo")
        with store.connect(write=True) as db:
            self.at = store.save(db, "demo", {"a.txt": store.put(db, b"original")}, None, "seed")["revision"]
        fake = patch.object(queue, "time", return_value=1000.0)
        self.clock = fake.start()
        self.addCleanup(fake.stop)

    def submit(self, key="one", **options):
        return queue.submit("demo", self.at, {"kind": "inspect"}, key, **options)["jobId"]

    def claim(self, worker="linux", **options):
        return queue.claim(worker, ["inspect"], **options)["job"]

    def test_request_replay_is_scoped_atomic_and_precedes_head_check(self):
        ids = parallel(6, lambda _: self.submit())
        self.assertEqual(len(set(ids)), 1)
        other = self.submit(actor="agent")
        self.assertNotEqual(other, ids[0])
        self.assertEqual(queue.actor(other), "agent")
        self.assertEqual(queue.actor(ids[0]), "owner")
        self.assertEqual(queue.listing("demo", 1, actor="owner")["jobs"], [queue.get(ids[0])])
        self.assertEqual(queue.listing(actor="agent")["jobs"], [queue.get(other)])
        self.assertNotIn("actor", queue.get(other))
        self.assertEqual(len(queue.listing()["jobs"]), 2)
        self.raises("REQUEST_CONFLICT", self.submit, priority=5)
        self.raises("REQUEST_CONFLICT", self.submit, attempts=1)
        self.raises(
            "REQUEST_CONFLICT", queue.submit, "demo", self.at, {"kind": "exec", "argv": ["python", "-V"]}, "one"
        )
        new = self.branch.commit(self.at, {"a.txt": "changed"})["revision"]
        self.raises("STALE_WORKSPACE", self.submit, "two")
        self.raises("REQUEST_CONFLICT", queue.submit, "demo", new, {"kind": "inspect"}, "one")
        queue.init()
        self.assertEqual(self.submit(), ids[0])
        self.assertFalse(queue.get(ids[0])["current"])
        self.assertEqual(len(queue.events(ids[0])["events"]), 1)

    def test_priority_fifo_and_expired_attempt_joins_tail(self):
        low = self.submit("low", priority=-5)
        high = self.submit("first", priority=5)
        peer = self.submit("second", priority=5)
        self.assertEqual(self.claim()["jobId"], high)
        self.clock.return_value += 30
        self.assertEqual(self.claim()["jobId"], peer)
        self.assertEqual(self.claim("two")["jobId"], high)
        self.assertEqual(self.claim("three")["jobId"], low)
        self.assertEqual(queue.get(high)["attempt"], 2)

    def test_mobile_batch_atomicity_ownership_and_replay(self):
        from simharbor.cloud_dispatch import dispatch

        specs = {"ios": {"kind": "ios"}, "android": {"kind": "android", "package": "dev.sample"}}
        args = {"name": "demo", "at": self.at, "specs": specs, "requestId": "f" * 32}
        request = {"op": "job.batch", "args": args}
        for role in ("agent", "worker"):
            self.raises("ACCESS_DENIED", dispatch, {"role": role}, request)
        self.raises(
            "INVALID_ARGUMENT",
            queue.mobile_batch,
            **dict(args, specs={"exec": {"kind": "exec", "argv": ["true"]}}),
        )
        self.raises("INVALID_ARGUMENT", queue.mobile_batch, **dict(args, specs={"ios": specs["android"]}))
        self.raises("INVALID_ARGUMENT", self.submit, "mobile:" + args["requestId"] + ":ios")
        # Exercise rollback even after the first job and its submitted event exist.
        real = queue._transition

        def fail_second(*values):
            real(*values)
            if queue._transition.call_count == 2:
                raise Failure("OUTAGE", "second")

        with patch.object(queue, "_transition", side_effect=fail_second):
            self.raises("OUTAGE", queue.mobile_batch, **args)
        self.assertEqual(queue.listing()["jobs"], [])
        batches = parallel(4, lambda _: dispatch({"role": "owner"}, request))
        self.assertTrue(all(b == batches[0] for b in batches))
        self.assertEqual(len(queue.listing()["jobs"]), 2)
        self.assertEqual(set(batches[0]), set(specs))
        self.raises("REQUEST_CONFLICT", queue.mobile_batch, **dict(args, specs={"ios": specs["ios"]}))
        changed = dict(specs, ios=dict(specs["ios"], debug=True))
        self.raises("REQUEST_CONFLICT", queue.mobile_batch, **dict(args, specs=changed))
        self.branch.commit(self.at, {"a.txt": "changed"})
        self.raises("STALE_WORKSPACE", queue.mobile_batch, **dict(args, requestId="e" * 32))
        for kind, old in queue.mobile_batch(**args).items():
            self.assertFalse(old["current"])
            self.assertEqual(old["jobId"], batches[0][kind]["jobId"])
            self.assertEqual(len(queue.events(old["jobId"])["events"]), 1)
        self.assertIsNone(self.claim("four"))

    def test_one_lease_per_job_and_worker_across_concurrent_connections(self):
        ids = [self.submit(str(i)) for i in range(5)]
        same = parallel(6, lambda _: self.claim())
        self.assertEqual([j["jobId"] for j in same if j], [ids[0]])
        others = parallel(8, lambda i: self.claim(f"agent{i}"))
        self.assertCountEqual([j["jobId"] for j in others if j], ids[1:])
        self.assertEqual(len({j["lease"] for j in same + others if j}), len(ids))
        self.assertEqual(sum(w["jobId"] is not None for w in queue.workers()["workers"]), 5)
        self.assertEqual(len(queue.workers()["workers"]), 9)

    def test_batch_history_groups_complete_sets_without_returning_specs_or_leases(self):
        from simharbor.cloud_dispatch import dispatch

        keys = ["a" * 32, "b" * 32, "c" * 32]
        specs = {
            "ios": {"kind": "ios", "subdir": "private"},
            "android": {"kind": "android", "package": "dev.sample"},
        }
        for uid in keys:
            queue.mobile_batch("demo", self.at, specs, uid)
        result = queue.batch_status(limit=2)["batches"]
        self.assertEqual([item["batchId"] for item in result], keys[:0:-1])
        self.assertTrue(all(set(item["jobs"]) == set(specs) for item in result))
        self.raises("INVALID_ARGUMENT", queue.batch_status, "*")
        self.raises("BATCH_MISSING", queue.batch_status, "e" * 32)
        self.raises("INVALID_ARGUMENT", queue.batch_status, limit=True)
        self.raises("INVALID_ARGUMENT", queue.batch_status, limit=30)
        self.raises("ACCESS_DENIED", dispatch, {"role": "agent"}, {"op": "job.batchStatus", "args": {}})
        job = queue.claim("mac", ["ios"])["job"]
        queue.progress("mac", job["jobId"], job["lease"], "build")
        snap = dispatch({"role": "owner"}, {"op": "job.batchStatus", "args": {"batchId": keys[0]}})
        self.assertEqual(len(snap["batches"]), 1)
        self.assertNotIn(job["lease"], str(snap))
        self.assertNotIn("private", str(snap))
        self.assertEqual(snap["batches"][0]["jobs"]["ios"]["lastStage"], "build")
        queue.progress("mac", job["jobId"], job["lease"], "device_wait")
        self.clock.return_value += 60
        self.assertEqual(queue.sweep()["requeued"], 1)
        requeued = queue.batch_status(batchId=keys[0])["batches"][0]["jobs"]["ios"]
        self.assertEqual(requeued["phase"], "queued")
        self.assertNotIn("lastStage", requeued)
        self.assertNotIn("stageAt", requeued)
        queue.claim("second", ["ios"], job_id=job["jobId"])
        again = queue.batch_status(batchId=keys[0])["batches"][0]["jobs"]["ios"]
        self.assertEqual(again["attempt"], 2)
        self.assertNotIn("lastStage", again)

    def test_batch_status_distinguishes_failure_from_later_cleanup(self):
        token = "4" * 32
        key = queue.mobile_batch("demo", self.at, {"ios": {"kind": "ios"}}, token)["ios"]["jobId"]
        job = queue.claim("mac", ["ios"], job_id=key)["job"]
        queue.progress("mac", key, job["lease"], "debug")
        queue.progress("mac", key, job["lease"], "cleanup")
        queue.finish(
            "mac",
            key,
            job["lease"],
            {
                "phase": "blocked",
                "error": "DEBUGGER_TIMEOUT",
                "stage": "debug",
                "debugAction": "stack",
                "details": "never share",
            },
            {},
        )
        result = queue.batch_status(token)["batches"][0]["jobs"]["ios"]
        self.assertEqual(result["lastStage"], "cleanup")
        self.assertEqual(result["failedStage"], "debug")
        self.assertEqual(result["debugAction"], "stack")
        self.assertEqual(result["error"], "DEBUGGER_TIMEOUT")
        self.assertNotIn("never share", str(result))

    def test_heartbeat_recovery_fences_old_tokens_and_limits_attempts(self):
        key = self.submit(attempts=2)
        job = self.claim(lease_seconds=5)
        claim = ("linux", key, job["lease"])
        for action in (queue.bound, queue.heartbeat):
            self.raises("LEASE_LOST", action, "other", key, job["lease"])
            self.raises("LEASE_LOST", action, "linux", key, "bad")
        self.raises("LEASE_LOST", complete, {**job, "worker": "other"})
        self.clock.return_value += 4
        self.assertEqual(queue.heartbeat(*claim, lease_seconds=10), {"expires": 1014})
        self.clock.return_value += 1
        self.assertEqual(queue.sweep(), {"requeued": 0, "blocked": 0})
        self.assertEqual(queue.bound(*claim), queue.get(key))
        self.assertEqual(queue.workers()["workers"][0]["lastSeen"], 1004)
        self.clock.return_value = 1014
        self.raises("LEASE_LOST", queue.bound, *claim)
        self.raises("LEASE_LOST", queue.heartbeat, *claim)
        self.raises("LEASE_LOST", complete, job)
        sweeps = parallel(6, lambda _: queue.sweep())
        self.assertEqual(sum(row["requeued"] for row in sweeps), 1)
        self.assertIsNone(queue.get(key)["worker"])
        next_job = self.claim()
        self.assertNotEqual(job["lease"], next_job["lease"])
        self.raises("LEASE_LOST", complete, job)
        self.raises("LEASE_LOST", queue.heartbeat, *claim)
        self.clock.return_value += 30
        sweeps = parallel(6, lambda _: queue.sweep())
        self.assertEqual(sum(row["blocked"] for row in sweeps), 1)
        self.assertIsNone(self.claim())
        self.raises("LEASE_LOST", complete, next_job)
        self.assertEqual(queue.outcome(key)["report"], {"phase": "blocked", "error": "LEASE_EXPIRED"})
        self.assertEqual(self.branch.result(key)["phase"], "blocked")
        self.assertEqual(
            [(e["event"], e["attempt"], e["phase"]) for e in queue.events(key)["events"]],
            [
                ("submitted", 0, "queued"),
                ("claimed", 1, "running"),
                ("expired", 1, "queued"),
                ("claimed", 2, "running"),
                ("expired", 2, "blocked"),
            ],
        )

    def test_cancellation_before_and_after_claim_releases_slot(self):
        pending = self.submit()
        self.assertEqual(queue.cancel(pending)["phase"], "cancelled")
        self.assertIsNone(self.claim())
        key = self.submit("two")
        claimed = self.claim()
        self.assertEqual(queue.cancel(key)["phase"], "cancelled")
        self.assertEqual(queue.cancel(key), queue.get(key))
        self.raises("LEASE_LOST", complete, claimed)
        self.raises("LEASE_LOST", queue.bound, "linux", key, claimed["lease"])
        self.assertEqual(len(queue.events(key)["events"]), 3)
        another = self.submit("three")
        self.assertEqual(self.claim()["jobId"], another)
        self.clock.return_value += 60
        queue.sweep()
        self.assertEqual(self.branch.result(key)["phase"], "cancelled")

    def test_cancel_racing_completion_commits_only_one_terminal_transition(self):
        key = self.submit()
        job = self.claim()

        def race(i):
            if i == 0:
                return queue.cancel(key)["phase"]
            try:
                return complete(job)["phase"]
            except Failure as exc:
                return exc.code

        results = parallel(2, race)
        self.assertIn(results, [["cancelled", "LEASE_LOST"], ["completed", "completed"]])
        self.assertEqual(len(queue.events(key)["events"]), 3)
        self.assertEqual(self.branch.result(key)["phase"], results[0])
        self.assertEqual(bool(queue.outcome(key)["artifacts"]), results[0] == "completed")

    def test_scoped_claim_job_kind_branch_and_revision_are_conjunctive(self):
        self.branch.fork("other")
        key = self.submit()
        other = queue.submit("other", self.at, {"kind": "inspect"}, "other", priority=10)
        later = self.branch.commit(self.at, {"a.txt": "new"})["revision"]
        newer = queue.submit("demo", later, {"kind": "inspect"}, "new", priority=10)
        self.assertIsNone(self.claim(name="other", job_id=key))
        self.assertIsNone(self.claim(at=later, job_id=key))
        self.assertIsNone(self.claim(name="other", at=later))
        self.assertIsNone(queue.claim("mac", ["ios", "android"], job_id=key)["job"])
        self.assertEqual(self.claim(job_id=key)["jobId"], key)
        self.assertEqual(self.claim("worker2", name="demo")["jobId"], newer["jobId"])
        self.assertEqual(self.claim("worker3", name="other", at=self.at)["jobId"], other["jobId"])
        self.assertEqual(queue.listing("other")["jobs"], [queue.get(other["jobId"])])
        self.assertEqual(queue.listing("demo", 1)["jobs"], [queue.get(newer["jobId"])])

    def test_terminal_receipt_replays_only_for_identical_output_and_original_worker(self):
        key = self.submit()
        job = self.claim()
        self.branch.commit(self.at, {"a.txt": "new"})
        receipts = parallel(4, lambda _: complete(job))
        result = receipts[0]
        self.assertTrue(all(r == result for r in receipts))
        self.assertFalse(result["current"])
        self.assertEqual(result["runId"], key)
        self.assertEqual(result["revision"], self.at)
        self.assertEqual(result["phase"], "completed")
        self.clock.return_value += 3600
        queue.init()
        self.assertEqual(complete(job), result)
        self.assertEqual(queue.cancel(key), result)
        self.raises("LEASE_LOST", complete, job, b'{"changed":true}')
        self.raises("LEASE_LOST", complete, {**job, "worker": "other"})
        self.raises("LEASE_LOST", queue.finish, "linux", key, job["lease"], {"phase": "blocked"}, {})
        self.raises("LEASE_LOST", queue.heartbeat, "linux", key, job["lease"])
        self.assertEqual(len(queue.events(key)["events"]), 3)
        receipt = queue.outcome(key)
        self.assertEqual(receipt["job"], result)
        self.assertEqual(receipt["report"], REPORT)
        self.assertEqual(
            receipt["artifacts"],
            {"report.json": {"sha256": hashlib.sha256(BODY).hexdigest(), "bytes": len(BODY)}},
        )
        self.assertEqual(self.branch.result(key)["artifacts"], receipt["artifacts"])
        self.assertEqual(queue.artifact(key, "report.json"), BODY)
        self.raises("INVALID_ARGUMENT", queue.artifact, key, "a.txt")
        self.assertEqual(self.branch.files()["files"], ["a.txt"])
        self.assertEqual(self.branch.read("a.txt")["text"], "new")
        local, _ = self.branch.begin("docker")
        self.raises("JOB_MISSING", queue.get, local)
        self.raises("JOB_MISSING", queue.artifact, local, "report.json")

    def test_lease_lost_during_publication_rolls_back_new_objects(self):
        key = self.submit()
        job = self.claim()
        self.clock.side_effect = [1001, 1030]
        self.raises("LEASE_LOST", complete, job)
        with store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM objects").fetchone()[0], 1)
        self.assertEqual(queue.outcome(key), {"job": queue.get(key), "report": None, "artifacts": {}})
        self.assertEqual(queue.get(key)["phase"], "running")

    def test_inspection_rejects_invalid_results_without_consuming_lease(self):
        key = self.submit()
        job = self.claim()
        ok = {"phase": "completed"}
        args = ("linux", key, job["lease"])
        for body in (
            None,
            {},
            {"phase": []},
            {"phase": "running"},
            {**ok, "log": "x" * (256 << 10)},
            {**ok, "elapsedMs": float("inf")},
        ):
            self.raises("INVALID_ARGUMENT", queue.finish, *args, body, {"report.json": b"{}"})
        for field in (*job, "artifacts", "actor", "requestId"):
            if field != "phase":
                self.raises(
                    "INVALID_ARGUMENT", queue.finish, *args, {**ok, field: "forged"}, {"report.json": b"{}"}
                )
        for artifacts in (
            [],
            {"report.json": b"{}"},
            {"report.json": ""},
            {"report.json": b"x" * ((32 << 20) + 1)},
            {"../report.json": b"{}"},
        ):
            with self.assertRaises(Failure):
                queue.finish(*args, ok, artifacts)
        self.assertEqual(complete(job)["phase"], "completed")

    def test_exec_declared_outputs_and_private_approval_view(self):
        spec = {"kind": "exec", "argv": ["python", "-V", "sensitive-arg"], "outputs": ["a.txt"]}
        key = queue.submit("demo", self.at, spec, "exec")["jobId"]
        self.assertIsNone(self.claim())
        job = queue.claim("guest", ["exec"], job_id=key)["job"]
        self.assertEqual(job["spec"], queue.spec(key))
        self.assertEqual(job["spec"]["argv"], spec["argv"])
        args = ("guest", key, job["lease"])
        report = {"phase": "completed", "exitCode": 0, "log": "sensitive-log"}
        with self.assertRaises(Failure):
            queue.finish(*args, report, {"other.txt": b"no"})
        queue.finish(*args, report, {"a.txt": b"unapplied"})
        self.assertEqual(queue.artifact(key, "a.txt"), b"unapplied")
        self.assertEqual(self.branch.read("a.txt")["text"], "original")
        for view in [queue.listing(), queue.get(key), queue.workers(), queue.events(key), self.branch.runs()]:
            self.assertNotIn("sensitive-arg", encode(view))
            self.assertNotIn("sensitive-log", encode(view))
            self.assertNotIn(job["lease"], encode(view))
            self.assertNotIn('"spec":', encode(view))
            self.assertNotIn('"report":', encode(view))

    def test_worker_block_is_terminal_and_idle_polls_refresh_contact(self):
        key = self.submit()
        job = self.claim()
        queue.finish("linux", key, job["lease"], {"phase": "blocked", "error": "WORKER_ERROR"}, {})
        self.clock.return_value += 50
        self.assertIsNone(self.claim())
        self.assertEqual(
            queue.workers()["workers"],
            [{"worker": "linux", "kinds": ["inspect"], "jobId": None, "expires": None, "lastSeen": 1050}],
        )
        self.assertEqual(queue.get(key)["phase"], "blocked")
        self.assertEqual(queue.get(key)["attempt"], 1)

    def test_native_passes_require_nonempty_passing_suites_and_fresh_state(self):
        for kind, options, counts, negative in (
            (
                "ios",
                {},
                {"passedTests": 2, "failedTests": 0, "skippedTests": 0, "totalTestCount": 2},
                {"failedTests": 1},
            ),
            (
                "android",
                {"package": "dev.harbor.demo"},
                {"tests": 3, "failures": 0, "errors": 0, "skipped": 0},
                {"skipped": 3},
            ),
        ):
            spec = dict(kind=kind, test=True, touchrig=True, **options)
            key = queue.submit("demo", self.at, spec, kind)["jobId"]
            lease = queue.claim("mac", [kind], name="demo", at=self.at)["job"]["lease"]
            state = {"fields": ["durationMs"], "seq": 1, "fresh": True}
            result = {
                "phase": "completed",
                "launched": True,
                "released": True,
                "tests": counts,
                "touchrig": state,
            }
            data = {
                "touchrig.json": b'{"route":"home","storage":{"durationMs":6400}}',
                "screen.png": b"\x89PNG\r\n\x1a\n",
            }
            for change in (
                {"tests": {}},
                {"tests": {**counts, **negative}},
                {"error": "TEST_FAILED"},
                {"touchrig": dict(state, fresh=False)},
                {"touchrig": dict(state, fields=[])},
            ):
                self.raises("INVALID_ARGUMENT", queue.finish, "mac", key, lease, {**result, **change}, data)
            self.assertEqual(queue.finish("mac", key, lease, result, data)["phase"], "completed")

    def test_limits_and_argument_types(self):
        for value in (True, -1, 0, 11):
            self.raises("INVALID_ARGUMENT", self.submit, attempts=value)
        for value in (True, -101, 101, "1"):
            self.raises("INVALID_ARGUMENT", self.submit, priority=value)
        for kinds in ("exec", [], [1], ["unknown"], ["inspect", "inspect"]):
            self.raises("INVALID_ARGUMENT", queue.claim, "linux", kinds)
        for value in (0, -1, False, 3601):
            self.raises("INVALID_ARGUMENT", self.claim, lease_seconds=value)
        self.raises("INVALID_ARGUMENT", queue.submit, "demo", None, {"kind": "inspect"}, "no-revision")
        self.raises("INVALID_ARGUMENT", self.submit, "")
        self.raises("INVALID_ARGUMENT", queue.listing, limit=0)
        self.assertEqual(queue.workers(), {"workers": []})
        self.assertEqual(queue.listing(), {"jobs": []})
