"""Progress is a bounded observation of an existing lease, never a job transition."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from simharbor import cloud_access as access
from simharbor import cloud_jobs
from simharbor import cloud_queue as queue
from simharbor import workspace_store as store
from simharbor.cloud_dispatch import dispatch
from tests.base import Case


def call(grant, op, **args):
    return dispatch(access.authenticate(grant["token"]), {"op": op, "args": args})


class ProgressTests(Case):
    def setUp(self):
        super().setUp()
        self.owner = {"token": access.token()}
        access.init(self.owner["token"])
        queue.init()
        with store.connect(write=True) as db:
            self.at = store.save(db, "app", {"guide": store.put(db, b"text")}, None, "seed")["revision"]
        clock = patch.object(queue, "time", return_value=1000.0)
        self.now = clock.start()
        self.addCleanup(clock.stop)

    def claim(self, kind="harmony"):
        spec = {"kind": kind}
        if kind in ("harmony", "android"):
            spec["package"] = "dev.example.stage"
        if kind == "exec":
            spec["argv"] = ["true"]
        key = queue.submit("app", self.at, spec, kind)["jobId"]
        grant = access.worker("mac-" + kind, [kind], name="app", at=self.at, job_id=key)
        job = call(grant, "worker.claim")["job"]
        return grant, {"jobId": key, "lease": job["lease"]}

    def test_progress_only_appends_native_attempt_events(self):
        for kind in cloud_jobs.MOBILE:
            with self.subTest(kind=kind):
                grant, scope = self.claim(kind)
                key = scope["jobId"]
                before = queue.outcome(key)
                workers = queue.workers()
                self.now.return_value += 1
                for stage in cloud_jobs.STAGES:
                    self.assertEqual(call(grant, "worker.progress", **scope, stage=stage), {"recorded": True})
                history = call(self.owner, "job.events", jobId=key)["events"]
                self.assertEqual(
                    [e["event"] for e in history],
                    ["submitted", "claimed"] + ["stage." + s for s in cloud_jobs.STAGES],
                )
                for event in history[2:]:
                    self.assertEqual(
                        (event["phase"], event["worker"], event["attempt"], event["at"]),
                        ("running", grant["worker"], 1, self.now.return_value),
                    )
                    self.assertEqual(set(event), {"seq", "event", "at", "phase", "worker", "attempt"})
                self.assertEqual(queue.outcome(key), before)
                self.assertEqual(queue.workers(), workers)
                call(grant, "worker.finish", **scope, report={"phase": "blocked", "error": "TEST"}, artifacts={})
                self.raises("LEASE_LOST", call, grant, "worker.progress", **scope, stage="build")
                self.assertEqual(queue.events(key)["events"][-1]["event"], "finished")

    def test_requires_matching_grant_scope_and_live_lease(self):
        grant, scope = self.claim()
        other = queue.submit("app", self.at, {"kind": "harmony", "package": "dev.example.stage"}, "other")
        branch = store.Workspace("app")
        branch.fork("copy", self.at)
        later = branch.commit(self.at, {"guide": "changed"})["revision"]
        for denied in (
            self.owner,
            access.agent("app", "editor", ["guide"], [], check=True),
            access.worker(grant["worker"], ["harmony"], name="app", at=self.at, job_id=other["jobId"]),
            access.worker(grant["worker"], ["harmony"], name="copy", at=self.at),
            access.worker(grant["worker"], ["harmony"], name="app", at=later),
            access.worker(grant["worker"], ["ios"], name="app", at=self.at),
        ):
            self.raises("ACCESS_DENIED", call, denied, "worker.progress", **scope, stage="device")
        foreign = access.worker("different", ["harmony"], name="app", at=self.at)
        self.raises("LEASE_LOST", call, foreign, "worker.progress", **scope, stage="device")
        self.raises("LEASE_LOST", call, grant, "worker.progress", **dict(scope, lease="a" * 43), stage="device")
        self.assertEqual(call(grant, "worker.progress", **scope, stage="device"), {"recorded": True})
        access.revoke(grant["grantId"])
        self.raises("AUTH_FAILED", call, grant, "worker.progress", **scope, stage="debug")
        self.assertEqual(len(queue.events(scope["jobId"])["events"]), 3)

    def test_evidence_grant_sees_only_the_finished_report_not_stage_history(self):
        grant, scope = self.claim("ios")
        key = scope["jobId"]
        call(grant, "worker.progress", **scope, stage="debug")
        report = {"phase": "blocked", "error": "DEBUG_TIMEOUT"}
        call(grant, "worker.finish", **scope, report=report, artifacts={})
        reviewer = access.agent("app", "reviewer", ["guide"], [], evidence=[key], check=True)
        self.assertEqual(call(reviewer, "job.result", jobId=key)["report"], report)
        self.raises("ACCESS_DENIED", call, reviewer, "job.events", jobId=key)
        self.raises("ACCESS_DENIED", call, reviewer, "worker.progress", **scope, stage="debug")

    def test_only_named_native_stages_no_extra_data(self):
        for kind in ("inspect", "exec", "cutleaf"):
            grant, scope = self.claim(kind)
            self.raises("ACCESS_DENIED", call, grant, "worker.progress", **scope, stage="device")
            self.assertEqual(len(queue.events(scope["jobId"])["events"]), 2)
        grant, scope = self.claim()
        for stage in (None, 1, True, [], {}, "Build", "build\n", "finished", "stage.launch", "x" * 1024):
            self.raises("INVALID_ARGUMENT", call, grant, "worker.progress", **scope, stage=stage)
        for extra in ({}, {"stage": "build", "log": "private"}, {"stage": "test", "attempt": 8}):
            self.raises("ACCESS_DENIED", call, grant, "worker.progress", **scope, **extra)
        self.assertEqual(len(queue.events(scope["jobId"])["events"]), 2)

    def test_recheck_lease_inside_write_even_if_cancelled_after_dispatch_check(self):
        grant, scope = self.claim()
        key = scope["jobId"]
        record = queue.progress

        def cancel_then_record(*args):
            queue.cancel(key)
            return record(*args)

        with patch.object(queue, "progress", side_effect=cancel_then_record):
            self.raises("LEASE_LOST", call, grant, "worker.progress", **scope, stage="device")
        self.assertEqual([e["event"] for e in queue.events(key)["events"]], ["submitted", "claimed", "cancelled"])

    def test_concurrent_duplicates_and_limit_reset_only_for_new_attempt(self):
        grant, scope = self.claim()
        key = scope["jobId"]
        with ThreadPoolExecutor(max_workers=5) as pool:
            receipts = list(pool.map(lambda _: call(grant, "worker.progress", **scope, stage="build"), range(10)))
        self.assertEqual(receipts.count({"recorded": True}), 1)
        self.assertEqual(receipts.count({"recorded": False}), 9)
        for i in range(1, 70):
            stage = "debug" if i % 2 else "build"
            self.assertEqual(call(grant, "worker.progress", **scope, stage=stage), {"recorded": i < 64})
        self.assertEqual(len(queue.events(key)["events"]), 66)
        self.now.return_value = queue.get(key)["expires"]
        self.raises("LEASE_LOST", call, grant, "worker.progress", **scope, stage="build")
        retry = call(grant, "worker.claim")["job"]
        self.assertEqual(retry["attempt"], 2)
        self.raises("LEASE_LOST", call, grant, "worker.progress", **scope, stage="debug")
        self.assertEqual(
            call(grant, "worker.progress", jobId=key, lease=retry["lease"], stage="debug"), {"recorded": True}
        )
        last = queue.events(key)["events"][-1]
        self.assertEqual((last["event"], last["attempt"]), ("stage.debug", 2))
