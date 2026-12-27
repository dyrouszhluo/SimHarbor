import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from simharbor import sandbox


class SandboxTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.cloud = self.home / "local"
        env = patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "PATH": str(self.home),
                "SIMHARBOR_CLOUD_HOME": str(self.cloud),
                "SIMHARBOR_CLOUD_PROFILE": "do-not-use",
                "SIMHARBOR_TOKEN": "do-not-print",
                "JAVA_HOME": str(self.home / "jdk"),
                "SIMHARBOR_HARMONY_TOOLS": str(self.home / "sdk"),
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)

    def executable(self, name):
        file = self.home / name
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text("#!/bin/sh\nexit 99\n")
        file.chmod(0o700)

    @patch.object(sys, "platform", "linux")
    def test_linux_needs_only_core_files_and_docker_for_static_check(self):
        with patch.object(subprocess, "Popen", side_effect=AssertionError("doctor must not execute tools")):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(3, sandbox.main(["doctor", "--json"]))
            report = json.loads(output.getvalue())
            self.assertFalse(report["ok"])
            self.assertTrue(report["checks"]["System Docker CLI"]["required"])
            self.executable("docker")
            report = sandbox.doctor()
            self.assertTrue(report["ok"])
            self.assertEqual(report["engine"], "docker")
            self.assertFalse(report["checks"]["Android JDK 17+"]["found"])
            self.cloud.mkdir(mode=0o700)
            self.cloud.chmod(0o755)
            self.assertFalse(sandbox.doctor()["ok"])

    @patch.object(sys, "platform", "darwin")
    @patch.object(sandbox.platform, "machine", return_value="arm64")
    def test_mac_can_bootstrap_lima_or_explicitly_select_docker(self, machine):
        for tool in ("curl", "shasum", "tar", "install"):
            self.executable(tool)
        os.environ["SIMHARBOR_ENGINE_HOME"] = str(self.home / ("a" * 70))
        self.assertFalse(sandbox.doctor()["checks"]["Lima path length"]["found"])
        os.environ["SIMHARBOR_ENGINE_HOME"] = "/tmp/test-engine"
        report = sandbox.doctor()
        self.assertTrue(report["ok"])
        self.assertEqual(report["engine"], "lima")
        os.environ["SIMHARBOR_CLOUD_ENGINE"] = "docker"
        self.assertFalse(sandbox.doctor()["ok"])
        self.executable("docker")
        self.assertTrue(sandbox.doctor()["ok"])

    def test_jdk_metadata_and_no_source_dependency_on_a_sibling(self):
        self.executable("jdk/bin/java")
        self.executable("jdk/bin/javac")
        for version, present in (("16", False), ("17.0.4", True)):
            (self.home / "jdk/release").write_text(f'JAVA_VERSION="{version}"\n')
            self.assertEqual(sandbox.doctor()["checks"]["Android JDK 17+"]["found"], present)
        with patch.object(sandbox, "ROOT", self.cloud):
            self.cloud.mkdir()
            (self.cloud / "borrowed").symlink_to(self.home / "jdk/release")
            self.assertFalse(sandbox._files("borrowed"))

    def test_incomplete_distribution_flags_missing_offline_reports_before_running_jobs(self):
        for absent in (
            "simharbor/web/native-review.css",
            "simharbor/web/trio-compare.js",
            "simharbor/sandbox_collect.py",
            "simharbor/sandbox_project.py",
        ):
            with (
                self.subTest(file=absent),
                patch.object(sandbox, "_files", side_effect=lambda *names, missing=absent: missing not in names),
            ):
                report = sandbox.doctor()
                self.assertFalse(report["checks"]["Coordinator and workers"]["found"])
                self.assertFalse(report["ok"])

    def test_local_commands_without_git_docker_or_credentials(self):
        (self.home / "python3").symlink_to(sys.executable)
        root = self.home / "FirstApp"

        def execute(*args, code=0):
            result = subprocess.run(
                [sandbox.ROOT / "scripts/sandbox", *args],
                cwd=self.home,
                capture_output=True,
                timeout=15,
            )
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)
            self.assertNotIn(b"do-not-", result.stdout + result.stderr)
            return json.loads(result.stdout)

        self.assertTrue(execute("new", root)["ok"])
        original = execute("check", "-p", root)["data"]["digest"]
        page = root / "shared/index.html"
        page.write_text(page.read_text().replace("FirstApp", "Edited"))
        self.assertEqual(execute("check", "-p", root, code=1)["error"]["code"], "ASSETS_STALE")
        self.assertEqual(len(execute("sync", "-p", root)["data"]["changed"]), 3)
        self.assertNotEqual(execute("check", "-p", root)["data"]["digest"], original)
        self.assertFalse(self.cloud.exists())

    def test_script_runs_outside_repo_without_creating_home_state_or_exposing_secrets(self):
        # Alpine's BusyBox env does not implement -S.
        self.assertNotIn(b"env -S", (sandbox.ROOT / "scripts/sandbox").read_bytes().splitlines()[0])
        (self.home / "python3").symlink_to(sys.executable)
        self.executable("docker")
        before = set(self.home.iterdir())
        result = subprocess.run(
            [sandbox.ROOT / "scripts/sandbox", "doctor", "--json"],
            cwd=self.home,
            env={**os.environ, "SIMHARBOR_CLOUD_ENGINE": "docker"},
            capture_output=True,
            timeout=15,
            check=True,
        )
        self.assertTrue(json.loads(result.stdout)["static"])
        self.assertEqual(before, set(self.home.iterdir()))
        self.assertNotIn(b"do-not-", result.stdout + result.stderr)
        self.assertNotIn(str(self.home).encode(), result.stdout)

    @patch.object(os, "execve")
    def test_operations_use_local_home_and_preserve_engine_configuration(self, execute):
        os.environ["SIMHARBOR_ENGINE_HOME"] = "selected"
        for args, script, forwarded in (
            (["up", "--workers", "0", "--port", "7890"], "cloud", ["up", "--port", "7890", "--workers", "0"]),
            (["status"], "cloud", ["status"]),
            (["down"], "cloud", ["down"]),
            (["smoke"], "smoke-cloud", ["--profile", str(self.cloud / "owner.json")]),
        ):
            sandbox.main(args)
            executable, command, env = execute.call_args.args
            self.assertEqual(env["PYTHONDONTWRITEBYTECODE"], "1")
            self.assertEqual(executable, sys.executable)
            self.assertEqual(command, [executable, str(sandbox.ROOT / "scripts" / script), *forwarded])
            self.assertNotIn("SIMHARBOR_CLOUD_PROFILE", env)
            self.assertEqual(env["SIMHARBOR_ENGINE_HOME"], "selected")
            self.assertEqual(env["SIMHARBOR_CLOUD_HOME"], str(self.cloud))
        self.assertEqual(os.environ["SIMHARBOR_CLOUD_PROFILE"], "do-not-use")
