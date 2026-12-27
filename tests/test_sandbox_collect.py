"""Evidence recovery needs a read-only coordinator, no project, CLI job files, or SDK."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from simharbor import cloud_compare, cloud_jobs, sandbox, sandbox_run
from simharbor.errors import Failure
from simharbor.sandbox_collect import collect
from tests.test_cloud_compare import PNG, Archive

BATCH = "b" * 32
IOS = "1" * 32


class ReadOnlyBatch(Archive):
    def __init__(self, *, suite=False):
        super().__init__(b"stock clip")
        self.calls = []
        if not suite:
            self.specs = {IOS: cloud_jobs.validate({"kind": "ios", "subdir": "private"})}
            self.results = {IOS: self.results[IOS]}
            self.results[IOS]["job"].update(current=False, phase="completed")
            self.results[IOS]["report"] = {
                "phase": "completed",
                "builder": "xcode",
                "launched": True,
                "released": True,
            }
            self.payloads[IOS] = {"screen.png": PNG}
            self.rehash(IOS)
        rows = {}
        for receipt in self.results.values():
            job = receipt["job"]
            rows[job["kind"]] = {k: job[k] for k in ("jobId", "phase", "attempt")}
        self.batch = {
            "batchId": BATCH,
            "workspace": "sample",
            "revision": self.at,
            "current": suite,
            "jobs": rows,
        }

    def call(self, op, **scope):
        self.calls.append(op)
        if op == "job.batchStatus" and scope == {"batchId": BATCH}:
            return {"batches": [self.batch]}
        if op in ("job.spec", "job.result", "workspace.manifest"):
            return super().call(op, **scope)
        raise AssertionError(op)


class CollectTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name) / "review"
        guard = patch("subprocess.Popen", side_effect=AssertionError("unexpected host command"))
        guard.start()
        self.addCleanup(guard.stop)

    def test_cli_collect_reads_only_the_selected_local_batch(self):
        client = ReadOnlyBatch()
        args = ["collect", "--batch-id", BATCH, "--out", str(self.out)]
        with patch.object(sandbox_run, "_owner", return_value=client), redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(sandbox.main(args), 0)
            self.assertEqual(json.loads(stdout.getvalue())["data"]["batchId"], BATCH)
            self.assertEqual(sandbox.main(args), 2)
        self.assertEqual(client.calls, ["job.batchStatus", "job.spec", "job.result"])
        self.assertTrue((self.out / "index.html").is_file())

    def test_linux_collect_preserves_negative_comparison_verdict(self):
        client = ReadOnlyBatch(suite=True)
        with (
            patch.object(sys, "platform", "linux"),
            patch.object(sandbox_run, "_owner", return_value=client),
            patch.object(cloud_compare, "compare", return_value={"agreement": {"passed": False}}),
            redirect_stdout(io.StringIO()) as stdout,
        ):
            self.assertEqual(sandbox.main(["collect", "--batch-id", BATCH, "--out", str(self.out)]), 1)
        self.assertFalse(json.loads(stdout.getvalue())["data"]["agreement"]["passed"])

    def test_historical_project_recovered_without_original_inputs(self):
        client = ReadOnlyBatch()
        result = collect(client, BATCH, self.out)
        self.assertEqual(client.calls, ["job.batchStatus", "job.spec", "job.result"])
        self.assertEqual(result["workspace"], "sample")
        self.assertEqual(result["revision"], client.at)
        self.assertFalse(result["platforms"]["ios"]["current"])
        self.assertEqual((self.out / "ios/screen.png").read_bytes(), PNG)
        self.assertEqual(json.loads((self.out / "ios/receipt.json").read_text()), client.results[IOS])
        page = Path(result["preview"]).read_text()
        self.assertIn(BATCH, page)
        self.assertNotIn("private", page)

    def test_incomplete_batch_never_downloads_publishes_or_retries(self):
        for phase in ("queued", "running", "blocked", "failed", "cancelled"):
            client = ReadOnlyBatch(suite=True)
            row = client.batch["jobs"]["harmony"]
            row.update(
                phase=phase,
                worker="private",
                locations=["private"],
                error="private details",
                failedStage="debug",
                debugAction="attach",
                failedStep=4,
            )
            with self.subTest(phase=phase), self.assertRaises(Failure) as caught:
                collect(client, BATCH, self.out)
            self.assertEqual(caught.exception.code, "RUN_INCOMPLETE")
            self.assertEqual(
                caught.exception.details["failures"]["harmony"],
                {"phase": phase, "stage": "debug", "debugAction": "attach", "failedStep": 4},
            )
            self.assertNotIn("private", str(caught.exception.public()))
            self.assertEqual(client.calls, ["job.batchStatus"])
            self.assertFalse(self.out.exists())

    def test_rejects_wrong_snapshot_or_evidence_before_publication(self):
        client = ReadOnlyBatch()
        receipt = client.results[IOS]
        for target, fields in (
            (client.batch, {"batchId": "c" * 32}),
            (client.batch, {"jobs": {"exec": client.batch["jobs"]["ios"]}}),
            (client.batch["jobs"], {"android": client.batch["jobs"]["ios"]}),
            (receipt["job"], {"name": "elsewhere"}),
            (receipt["job"], {"revision": "c" * 32}),
            (receipt["job"], {"attempt": True}),
            (receipt["job"], {"jobId": "c" * 32}),
            (receipt["job"], {"kind": "android"}),
            (receipt["report"], {"phase": "verified"}),
            (receipt["report"], {"jobId": "c" * 32}),
            (client.specs, {IOS: {"kind": "android", "package": "example.app"}}),
            (client.specs[IOS], {"debug": True}),
            (client.payloads[IOS], {"screen.png": b"invalid"}),
        ):
            with self.subTest(fields=fields), patch.dict(target, fields), self.assertRaises(Failure):
                collect(client, BATCH, self.out)
            self.assertFalse(self.out.exists())

    def test_only_complete_debug_cutleaf_batches_go_to_strict_comparison(self):
        client = ReadOnlyBatch(suite=True)
        sample = self.out.parent / "sample"
        sample.write_bytes(b"stock clip")
        with patch.object(cloud_compare, "SAMPLE", sample):
            # The fixture has an entry stop but no actual split frame.
            with self.assertRaises(Failure) as caught:
                collect(client, BATCH, self.out)
            self.assertEqual(caught.exception.code, "DEBUG_MISMATCH")
            self.assertFalse(self.out.exists())

        with patch.object(cloud_compare, "compare", return_value={"agreement": {"passed": False}}) as compare:
            with (
                patch.dict(client.results[IOS]["report"]["debug"], backend="ark-cdp"),
                self.assertRaises(Failure),
            ):
                collect(client, BATCH, self.out)
            with patch.dict(client.specs[IOS], debug=False), self.assertRaises(Failure):
                collect(client, BATCH, self.out)
            with patch.dict(client.batch["jobs"]):
                del client.batch["jobs"]["harmony"]
                with self.assertRaises(Failure):
                    collect(client, BATCH, self.out)
            compare.assert_not_called()
            result = collect(client, BATCH, self.out)
            self.assertEqual(result, {"batchId": BATCH, "agreement": {"passed": False}})
            self.assertEqual(compare.call_args.args[1:], (list(client.results), self.out))
            self.assertEqual(compare.call_args.kwargs, {"require_split": True})
