"""All process and device operations here are fakes."""

import io
import json
import stat
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from simharbor import cli, devices, ios_profile, runtime
from simharbor.contract import OPS
from simharbor.errors import Failure
from simharbor.session import Session
from tests.base import Case


class ProfileTests(Case):
    def setUp(self):
        super().setUp()
        self.state["installed"] = {"pid": 713, "bundleId": "dev.example.Probe"}
        devices.save(self.state)
        self.session = Session("alpha")
        self.artifacts = devices.path_for("alpha") / "artifacts"
        self.verify = self.replace(devices, "verify", return_value="Booted")
        self.idle = self.replace(ios_profile, "idle")
        self.bound = (713, self.root / "Probe")
        self.target = self.replace(runtime, "target", return_value=self.bound)
        self.run = self.replace(subprocess, "run", side_effect=self.probe)
        self.ps = self.replace(runtime, "run", return_value="12.5 42 S")
        self.sim = self.replace(runtime, "sim", return_value="test-message token=privatevalue")
        self.replace(ios_profile.time, "sleep")

    def replace(self, obj, key, **kwargs):
        mock = patch.object(obj, key, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def probe(self, cmd, **options):
        self.assertNotIn("shell", options)
        self.assertNotIn("SIMHARBOR_TOKEN", options["env"])
        self.assertEqual(options["stdin"], subprocess.DEVNULL)
        self.assertIn(self.artifacts, Path(options["cwd"]).parents)
        self.assertLessEqual(options["timeout"], 90)
        if cmd[0] == "/usr/bin/sample":
            self.assertEqual(cmd[1:-1], ["713", "2", "5", "-file"])
            self.assertEqual(Path(cmd[-1]).parent, Path(options["cwd"]))
            Path(cmd[-1]).write_text("call tree /Users/someone/Probe")
        elif cmd[0] == "/usr/bin/leaks":
            self.assertEqual(cmd[1:], ["-noContent", "713"])
            options["stdout"].write(b"Process 713: 3 leaks for 120 total leaked bytes.\n")
            return subprocess.CompletedProcess(cmd, 1)
        else:
            self.assertIn(
                cmd,
                [
                    ["/usr/bin/vmmap", "-summary", "713"],
                    ["/usr/bin/heap", "-noContent", "713"],
                    ["/usr/sbin/lsof", "-nPl", "-p", "713"],
                ],
            )
            options["stdout"].write(b"diagnostic token=privatevalue")
        return subprocess.CompletedProcess(cmd, 0)

    def test_local_cli_captures_one_launch_and_only_returns_summary(self):
        self.assertFalse(any("profile" in key for key in OPS))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["profile", "alpha", "--seconds", "2", "--include", "all"]), 0)
        result = json.loads(out.getvalue())["data"]
        self.assertNotIn("privatevalue", out.getvalue())
        self.assertNotIn("test-message", out.getvalue())
        self.assertNotIn("call tree", out.getvalue())
        path = Path(result.pop("report"))
        self.assertEqual(json.loads(path.read_text()), result)
        self.assertEqual(path.parent.parent, self.artifacts)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        sections = result["sections"]
        self.assertEqual(set(sections), set(ios_profile.SECTIONS))
        self.assertEqual(result["phase"], "captured")
        self.assertEqual(sections["perf"]["samples"], 3)
        self.assertEqual(sections["perf"]["peakRssBytes"], 42 * 1024)
        self.assertEqual(sections["leaks"]["leakCount"], 3)
        self.assertEqual(self.run.call_count, 5)
        self.assertEqual(self.ps.call_count, 3)
        self.assertEqual(self.ps.call_args.args[0][:3], ["/bin/ps", "-p", 713])
        self.assertIn("processIdentifier == 713", self.sim.call_args.args)
        self.assertIn("2s", self.sim.call_args.args)
        self.assertEqual(len(list(path.parent.iterdir())), 8)
        for file in path.parent.iterdir():
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
            self.assertNotIn("privatevalue", file.read_text())
            self.assertNotIn("someone", file.read_text())

    def test_no_pid_flags_custom_argv_or_unbounded_windows(self):
        for flag in ("--pid", "--command", "--output"):
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                cli.main(["profile", "alpha", flag, "432"])
        for include in ("", "../log", "all,perf", "logs,logs", "stacks,", "lsof -p 123"):
            self.raises("INVALID_ARGUMENT", ios_profile.capture, self.session, 1, include)
        for seconds in (0, True, 61, 1.5):
            self.raises("INVALID_ARGUMENT", ios_profile.capture, self.session, seconds, "perf")
        self.verify.assert_not_called()
        self.run.assert_not_called()

    def test_blocks_unverified_instance_assignment_debugger_and_unsafe_pid(self):
        self.state["task"] = "work"
        devices.save(self.state)
        self.raises("TASK_ACTIVE", ios_profile.capture, self.session, 1, "memory")
        self.verify.assert_not_called()
        self.state.pop("task")
        devices.save(self.state)
        self.verify.return_value = "Shutdown"
        self.raises("NOT_BOOTED", ios_profile.capture, self.session, 1, "memory")
        self.verify.return_value = "Booted"
        self.idle.side_effect = Failure("DEBUGGER_ATTACHED", "detach", 3)
        self.raises("DEBUGGER_ATTACHED", ios_profile.capture, self.session, 1, "memory")
        self.idle.side_effect = None
        for pid in (-1, 0, True, "713", None):
            self.state["installed"]["pid"] = pid
            devices.save(self.state)
            self.raises("APP_NOT_RUNNING", ios_profile.capture, self.session, 1, "memory")
        self.target.assert_not_called()
        self.run.assert_not_called()

    def test_pid_reuse_discards_everything_even_after_a_successful_probe(self):
        self.target.side_effect = [self.bound, self.bound, Failure("DEBUGGER_TARGET_CHANGED", "bad", 3)]
        self.raises("DEBUGGER_TARGET_CHANGED", ios_profile.capture, self.session, 2, "memory,heap")
        self.run.assert_called_once()
        self.assertFalse(list(self.artifacts.iterdir()))
        self.target.side_effect = [self.bound, self.bound, (900, self.bound[1])]
        self.raises("TARGET_MISMATCH", ios_profile.capture, self.session, 2, "memory")
        self.assertFalse(list(self.artifacts.iterdir()))

    def test_missing_tool_timeout_permission_and_log_failure_keep_verified_partial_results(self):
        self.run.side_effect = [FileNotFoundError(), PermissionError(), subprocess.TimeoutExpired("lsof", 30)]
        self.sim.side_effect = Failure("COMMAND_FAILED", "sensitive", 4, detail="privatevalue")
        out = io.StringIO()
        with redirect_stdout(out):
            status = cli.main(["profile", "alpha", "--include", "perf,logs,memory,heap,lsof", "--seconds", "1"])
        self.assertEqual(status, 3)
        self.assertNotIn("privatevalue", out.getvalue())
        error = json.loads(out.getvalue())["error"]
        self.assertEqual(error["code"], "PROFILE_BLOCKED")
        self.assertEqual(error["phase"], "blocked")
        sections = error["sections"]
        self.assertEqual(sections["memory"]["reason"], "tool_missing")
        self.assertEqual(sections["heap"]["reason"], "permission_denied")
        self.assertEqual(sections["lsof"]["reason"], "timeout")
        self.assertEqual(sections["logs"]["reason"], "COMMAND_FAILED")
        root = Path(error["report"]).parent
        self.assertEqual({p.name for p in root.iterdir()}, {"report.json", "perf.json"})

    def test_leaks_nonzero_is_not_automatically_a_finding(self):
        def denied(cmd, **kwargs):
            kwargs["stdout"].write(b"Process 999: 17 leaks for 500 total leaked bytes.")
            kwargs["stderr"].write(b"privatevalue")
            return subprocess.CompletedProcess(cmd, 1)

        self.run.side_effect = denied
        exc = self.raises("PROFILE_BLOCKED", ios_profile.capture, self.session, 1, "leaks")
        self.assertNotIn("privatevalue", str(exc.public()))
        self.assertFalse((Path(exc.details["report"]).parent / "leaks.txt").exists())

    def test_artifact_symlink_never_followed(self):
        self.artifacts.symlink_to(self.root)
        self.raises("UNSAFE_PATH", ios_profile.capture, self.session, 1, "memory")
        self.run.assert_not_called()
