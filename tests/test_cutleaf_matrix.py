"""Keep the public CLI walkthrough reproducible without devices."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from examples.cloud import cutleaf_matrix as matrix
from examples.cloud import recheck
from simharbor import cloud_jobs
from simharbor.errors import Failure


class CutleafMatrix(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "a new folder"
        self.ids = {k: f"{i:032x}" for i, k in enumerate(matrix.SIZES, 1)}
        self.pin = ["--workspace", "reviewed", "--at", "0" * 32]
        self.log = []
        self.receipts = {}
        self.change = None
        self.bazel = False

    def batch_args(self):
        return [a for k, v in self.ids.items() for a in ("--batch", k + "=" + v)]

    def reply(self, command, dest):
        self.log.append(command)
        if command[0] == "collect":
            ratio = next(k for k, v in self.ids.items() if v == command[-1])
        else:
            ratio = command[command.index("--crop") + 1]
        self.assertEqual(dest, self.out / ratio.replace(":", "x"))
        size = cloud_jobs.CROPS[cloud_jobs.CROP_SUITES[ratio]]
        data = {
            "workspace": "reviewed",
            "revision": self.pin[-1],
            "sourceSha256": "c" * 64,
            "crop": ratio,
            "current": command[0] == "cutleaf",
            "batchId": self.ids[ratio],
            "agreement": {"passed": True},
            "platforms": {
                k: {
                    "jobId": f"{len(self.log) * 10 + i:032x}",
                    "builder": {"ios": "xcode", "android": "gradle", "harmony": "hvigor"}[k],
                    **(
                        {"tests": {"passedTests": 5}}
                        if k == "ios"
                        else {"tests": {"tests": 25}}
                        if k == "android"
                        else {}
                    ),
                    "media": {"width": size.width, "height": size.height},
                    "passed": True,
                    "debug": {"top": {"name": "split"}},
                    "frames": {"count": 113},
                    "sound": {"audioLagMs": -2.5},
                }
                for i, k in enumerate(cloud_jobs.MOBILE)
            },
            "pairs": [
                {"frames": {"minLumaCorrelation": 0.999, "peakLumaMae": i, "maxPtsDeltaMs": 0}} for i in range(3)
            ],
        }
        if self.bazel:
            ios = data["platforms"]["ios"]
            ios["builder"] = "bazel"
            del ios["tests"]
        if self.change and len(self.log) == 2:
            self.change(data)
        self.receipts[cloud_jobs.CROP_SUITES[ratio]] = {k: v for k, v in data.items() if k != "batchId"}
        return data

    def execute(self, *args, code=0):
        with (
            patch.object(matrix, "invoke", side_effect=self.reply),
            redirect_stderr(io.StringIO()),
            redirect_stdout(io.StringIO()) as result,
        ):
            self.assertEqual(matrix.main([*args, "--out", str(self.out)]), code)
            return json.loads(result.getvalue())

    def test_fresh_upload_once_and_then_use_its_revision(self):
        reply = self.execute("run", "--offline", "--allow-harmony-window", "--device-limit", "1")
        self.assertEqual(len(self.log), 5)
        self.assertNotIn("--workspace", self.log[0])
        for command in self.log[1:]:
            where = command.index("--workspace")
            self.assertEqual(command[where : where + 4], self.pin)
            self.assertIn("--offline", command)
            self.assertIn("--allow-harmony-window", command)
            self.assertNotIn("--allow-unsigned-emulator", command)
            self.assertEqual(command[command.index("--device-limit") + 1], "1")
        data = json.loads((self.out / "matrix.json").read_bytes())
        self.assertEqual(data["crops"], reply["data"]["crops"])
        self.assertEqual(len(data["crops"]), 5)
        self.assertEqual(data["profile"], "xcode")
        self.assertEqual(data["crops"]["4:3"]["builders"]["ios"], "xcode")
        self.assertEqual(data["crops"]["4:3"]["tests"]["android"]["tests"], 25)
        self.assertEqual(data["crops"]["9:16"]["peakLumaMae"], 2)
        self.assertEqual(data["crops"]["4:5"]["maxAbsAudioLagMs"], 2.5)
        page = (self.out / "index.html").read_text("utf-8")
        self.assertIn("当前版本", page)
        self.assertNotIn("{{", page)
        self.assertNotIn(str(self.out), page)
        for item in data["crops"].values():
            self.assertIn('href="' + item["report"] + '"', page)
        self.assertFalse(self.execute("run", code=1)["ok"])
        self.assertEqual(len(self.log), 5)

    def test_collect_only_and_label_historical_receipts(self):
        self.execute("collect", *self.batch_args())
        self.assertEqual(self.log, [["collect", "--batch-id", batch] for batch in self.ids.values()])
        self.assertIn("历史版本", (self.out / "index.html").read_text("utf-8"))

    def test_local_recheck_binds_all_five_folders_before_decoding(self):
        self.execute("run")
        saved = self.out / "matrix.json"
        data = json.loads(saved.read_bytes())
        source = self.out / "clip"
        source.write_bytes(b"fixture")
        for ratio in matrix.SIZES:
            folder = self.out / ratio.replace(":", "x")
            folder.mkdir()
            (folder / "Coast.mp4").write_bytes(source.read_bytes())

        def verified(folder, suite):
            self.assertEqual(folder, self.out / self.receipts[suite]["crop"].replace(":", "x"))
            return self.receipts[suite], 18

        with (
            patch.object(recheck.cloud_compare, "SAMPLE", source),
            patch.object(recheck, "verify", side_effect=verified),
            patch.object(recheck.cloud_compare, "measure_exports") as decode,
            patch.object(matrix.subprocess, "run", side_effect=AssertionError("unexpected command")),
        ):
            report = recheck.recheck_matrix(self.out, False)
            self.assertTrue(report["passed"])
            self.assertFalse(report["decoded"])
            self.assertEqual(report["verifiedArtifacts"], 90)
            self.assertEqual(set(report["crops"]), set(matrix.SIZES))
            with (
                patch.object(recheck.media_check, "available", return_value=True),
                redirect_stdout(io.StringIO()) as output,
            ):
                # A single independently decoded failure must override five saved passes.
                def measure(folder, reference, suite, platforms):
                    row = self.receipts[suite]
                    return platforms, row["pairs"], {"passed": row["crop"] != "4:3"}

                decode.side_effect = measure
                self.assertEqual(recheck.main(["--matrix", str(self.out), "--decode"]), 1)
                decoded = json.loads(output.getvalue())
                self.assertTrue(decoded["decoded"])
                self.assertFalse(decoded["passed"])
                self.assertFalse(decoded["crops"]["4:3"]["agreement"]["passed"])
                self.assertEqual(decode.call_count, 5)
                decode.reset_mock()
            for change in (
                lambda d: d["crops"].pop("9:16"),
                lambda d: d.update(revision="c" * 32),
                lambda d: d.update(profile="bazel"),
                lambda d: d["crops"]["1:1"].update(peakLumaMae=0),
                lambda d: d["crops"]["4:3"].update(report="../elsewhere/index.html"),
                lambda d: d["crops"]["4:5"].update(batchId=self.ids["1:1"]),
                lambda d: d["crops"]["16:9"]["jobs"].update(android="a" * 32),
            ):
                bad = deepcopy(data)
                change(bad)
                saved.write_text(json.dumps(bad))
                with self.assertRaises(Failure):
                    recheck.recheck_matrix(self.out, True)
            saved.write_text(json.dumps(data))
            (self.out / "9x16/Coast.mp4").write_bytes(b"different clip")
            with self.assertRaises(Failure):
                recheck.recheck_matrix(self.out, True)
            decode.assert_not_called()

    def test_bazel_resume_requires_explicit_builder_and_records_skipped_xctest(self):
        self.bazel = True
        self.execute("run", *self.pin, *self.batch_args()[:2], code=1)
        self.assertEqual(len(self.log), 1)
        self.out = self.out.parent / "with bazel"
        reply = self.execute("run", "--profile", "bazel", *self.pin, *self.batch_args()[:2])
        self.assertEqual(reply["data"]["profile"], "bazel")
        self.assertNotIn("ios", reply["data"]["crops"]["4:5"]["tests"])
        self.assertIn("未运行 XCTest", (self.out / "index.html").read_text("utf-8"))

    def test_resume_validates_reused_ids_before_starting_any_new_workers(self):
        self.execute("run", *self.pin, *self.batch_args()[:4])
        self.assertEqual([args[0] for args in self.log], ["collect"] * 2 + ["cutleaf"] * 3)
        self.assertTrue(all("--at" in args for args in self.log[2:]))

    def test_from_matrix_rechecks_identifiers_and_carries_forward_the_build_profile(self):
        self.bazel = True
        self.execute("run", "--profile", "bazel")
        prior = self.out / "matrix.json"
        self.out = self.out.parent / "recovered"
        self.log.clear()
        self.execute("collect", "--from-matrix", str(prior))
        self.assertEqual([c[0] for c in self.log], ["collect"] * 5)
        data = json.loads(prior.read_bytes())
        data["crops"].pop("1:1")
        data["crops"]["4:5"]["peakLumaMae"] = -500
        prior.write_text(json.dumps(data))
        self.log.clear()
        self.out = self.out.parent / "resumed"
        for args in ([], ["--workspace", "different", "--at", self.pin[-1]], [*self.pin, "--profile", "xcode"]):
            with self.assertRaises(SystemExit):
                self.execute("run", "--from-matrix", str(prior), *args)
        self.assertFalse(self.log)
        result = self.execute("run", "--from-matrix", str(prior), *self.pin)
        self.assertEqual([c[0] for c in self.log], ["collect"] * 4 + ["cutleaf"])
        self.assertIn("bazel", self.log[-1])
        self.assertIn("1:1", self.log[-1])
        self.assertEqual(result["data"]["crops"]["4:5"]["peakLumaMae"], 2)
        self.assertFalse((self.out / ".matrix.tmp").exists())

    def test_first_failure_keeps_its_batch_address_and_phase_machine_readable(self):
        failure = {
            "code": "RUN_INCOMPLETE",
            "batchId": self.ids["9:16"],
            "failures": {"ios": {"error": "STREAM_UNAVAILABLE", "stage": "export"}},
        }
        proc = CompletedProcess([], 1, json.dumps({"ok": False, "error": failure}).encode())
        with (
            patch.object(matrix.subprocess, "run", return_value=proc) as invoke,
            redirect_stdout(io.StringIO()) as output,
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(matrix.main(["run", "--out", str(self.out)]), 1)
        self.assertEqual(json.loads(output.getvalue())["error"], failure)
        invoke.assert_called_once()
        self.assertFalse((self.out / "matrix.json").exists())

    def test_reject_partial_recovery_or_ambiguous_ids(self):
        some = self.batch_args()[:2]
        for args in (
            ["run", *some],
            ["run", "--workspace", "only"],
            ["collect", *some],
            ["collect", *self.batch_args(), *some],
            ["run", *self.pin, "--batch", "9:16=../x"],
        ):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.execute(*args)
        self.assertEqual(self.log, [])

    def test_mixed_or_failed_evidence_stops_before_new_builds(self):
        for i, edit in enumerate(
            (
                lambda d: d.update(revision="d" * 32),
                lambda d: d.update(workspace="other"),
                lambda d: d.update(sourceSha256="e" * 64),
                lambda d: d.update(batchId="f" * 32),
                lambda d: d.update(crop="9:16"),
                lambda d: d.update(look="Amber"),
                lambda d: d["platforms"]["ios"].update(builder="bazel"),
                lambda d: d["platforms"]["ios"].pop("tests"),
                lambda d: d["platforms"]["android"].pop("tests"),
                lambda d: d["agreement"].update(passed=False),
                lambda d: d["platforms"]["android"]["media"].update(width=1),
                lambda d: d["platforms"]["ios"]["frames"].update(count=112),
                lambda d: d["platforms"]["harmony"]["debug"]["top"].update(name="unrelated"),
            )
        ):
            with self.subTest(index=i):
                self.out = Path(self.tmp.name) / str(i)
                self.log.clear()
                self.change = edit
                self.assertFalse(self.execute("run", *self.pin, *self.batch_args()[:4], code=1)["ok"])
                self.assertEqual([args[0] for args in self.log], ["collect", "collect"])
                self.assertFalse((self.out / "index.html").exists())
                self.assertEqual(len(json.loads((self.out / "matrix.json").read_bytes())["crops"]), 1)
