"""The optional private engine can take longer than limactl's first boot deadline."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from simharbor import containers
from simharbor.errors import Failure
from simharbor.host import ROOT
from tests.base import Case


class ContainerTests(Case):
    def test_reuse_requires_exact_sources_and_existing_immutable_image(self):
        root = self.root / "source"
        root.mkdir()
        (root / ".dockerignore").write_text("**\n!Dockerfile\n!web\n!web/**\n")
        (root / "Dockerfile").write_text("FROM scratch\nCOPY web ./web\n")
        (root / "web").mkdir()
        js = root / "web/app.js"
        js.write_text("v1")
        builds = []
        available = set()

        def docker(argv, **_):
            if argv[1] == "image":
                return argv[-1] if argv[-1] in available else None
            self.assertEqual(argv[:2], ["docker", "build"])
            key = "sha256:" + str(len(builds) + 1) * 64
            builds.append(key)
            available.add(key)
            argv[argv.index("--iidfile") + 1].write_text(key)

        with (
            patch.object(containers, "ROOT", root),
            patch.object(containers.shutil, "which", return_value="docker"),
            patch.object(containers, "run", side_effect=docker),
        ):
            original = containers.build()
            (root / "unrelated.txt").write_text("outside whitelist")
            self.assertEqual(containers.build(), original)
            _, command = containers.command(port=7418)
            self.assertEqual(command[-2], original)
            self.assertNotIn(containers.TAG, command)
            available.clear()
            self.assertNotEqual(containers.build(), original)
            js.write_text("v2")
            self.assertNotEqual(containers.build(), builds[1])
            self.assertEqual(len(builds), 3)
            (root / ".dockerignore").write_text("**\n!app*")
            self.assertIsNone(containers.source_key(root))

    def test_build_timeout_preserves_reason_and_log_location(self):
        with (
            patch.object(containers.shutil, "which", return_value="/tools/docker"),
            patch.object(containers, "run", side_effect=Failure("TIMEOUT", "timeout", 4)) as run,
        ):
            error = self.raises("IMAGE_BUILD_FAILED", containers.build)
        self.assertEqual(run.call_args.kwargs["timeout"], 1800)
        self.assertEqual(error.details["reason"], "TIMEOUT")
        self.assertEqual(error.details["log"], str(self.root / "local/docker-build.log"))

    def test_gateway_and_driver_are_confined_to_their_roles(self):
        with patch.object(containers, "build"):
            _, gateway = containers.command(port=17001)
            _, driver = containers.command()
        for flags in (gateway, driver):
            self.assertIn("--read-only", flags)
            self.assertIn("--cap-drop=ALL", flags)
            self.assertIn("65532:65532", flags)
            self.assertIn("--security-opt=no-new-privileges", flags)
            self.assertFalse(set(flags) & {"--privileged", "--mount", "--volume", "-v"})
        self.assertIn("--network=none", driver)
        self.assertNotIn("--publish", driver)
        self.assertIn("127.0.0.1:17001:8080", gateway)
        self.assertEqual(gateway[-1], "gateway")


class EngineLauncherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="harbor-boot-", dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.script = self.root / "scripts/isolated"
        self.script.parent.mkdir()
        shutil.copy2(ROOT / "scripts/isolated", self.script)
        self.binary = self.root / ".tools/engine/bin"
        self.binary.mkdir(parents=True)
        self.guest = self.root / "state/lima/harbor"
        self.log = self.root / "trace"
        self.log.touch()
        self.executable(self.binary / "uname", 'case "$1" in -s) echo Darwin;; -m) echo arm64;; *) exit 1;; esac')
        self.executable(
            self.binary / "limactl",
            """
echo "lima $*" >> "$TRACE"
case "$1" in
  create) mkdir -p "$LIMA_HOME/harbor"; touch "$LIMA_HOME/harbor/lima.yaml" ;;
  list) if test -f "$LIMA_HOME/degraded"; then echo Running; else echo "$VM_STATE"; fi ;;
  start)
    test "$VM_STATE" != Failed
    if test "$VM_STATE" = Degraded; then touch "$LIMA_HOME/degraded"; exit 1; fi
    touch "$LIMA_HOME/ready" ;;
  *) exit 11 ;;
esac""",
        )
        self.executable(
            self.binary / "docker",
            """
test "$DOCKER_HOST" = "unix://$LIMA_HOME/harbor/sock/docker.sock"
test -z "${DOCKER_CONTEXT-}"
echo "docker $1" >> "$TRACE"
test -f "$LIMA_HOME/ready" """,
        )
        self.executable(self.binary / "sleep", 'echo waiting >> "$TRACE"; touch "$LIMA_HOME/ready"')
        self.executable(self.binary.parent / "docker-config/cli-plugins/docker-buildx", "exit 0")

    @staticmethod
    def executable(path, source):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nset -eu\n" + source.strip() + "\n")
        path.chmod(0o700)

    def launch(self, command, state="Stopped"):
        env = {
            **os.environ,
            "SIMHARBOR_HOME": str(self.root / "state"),
            "VM_STATE": state,
            "TRACE": str(self.log),
            "PATH": str(self.binary) + os.pathsep + os.environ["PATH"],
            "DOCKER_CONTEXT": "unrelated",
        }
        return subprocess.run([self.script, command], env=env, capture_output=True, timeout=30, text=True)

    def test_status_and_stop_before_setup_are_side_effect_free(self):
        for command in ("status", "stop"):
            self.assertEqual(self.launch(command).returncode, 0)
        self.assertFalse(self.guest.exists())
        self.assertEqual(self.log.read_text(), "")

    def test_first_boot_sets_longer_provisioning_timeout(self):
        reply = self.launch("start")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        events = self.log.read_text()
        self.assertIn("lima create --name=harbor --tty=false --mount-none", events)
        self.assertIn("lima start --tty=false --timeout=30m harbor", events)
        self.assertTrue(events.endswith("docker version\n"))

    def test_failed_boot_is_reported_without_replacing_the_disk(self):
        reply = self.launch("start", "Failed")
        self.assertEqual(reply.returncode, 3)
        self.assertIn("retry start", reply.stderr)
        self.assertTrue((self.guest / "lima.yaml").exists())
        self.assertNotIn("waiting", self.log.read_text())

    def test_boot_probe_expiring_during_install_keeps_waiting_for_docker(self):
        reply = self.launch("start", "Degraded")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertIn("degraded boot", reply.stderr)
        events = self.log.read_text()
        self.assertEqual(events.count("lima start"), 1)
        self.assertEqual(events.count("waiting"), 1)
        self.assertTrue(events.endswith("docker version\n"))

    def test_status_distinguishes_guest_and_engine(self):
        self.guest.mkdir(parents=True)
        (self.guest / "lima.yaml").touch()
        reply = self.launch("status", "Running")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertIn("Running", reply.stdout)
        self.assertIn("not ready", reply.stdout)
        self.assertNotIn("lima start", self.log.read_text())

    def test_running_vm_has_a_deadline(self):
        self.guest.mkdir(parents=True)
        (self.guest / "lima.yaml").touch()
        self.executable(
            self.binary / "date", 'if test -f "$TRACE.time"; then echo 1800; else touch "$TRACE.time"; echo 0; fi'
        )
        reply = self.launch("start", "Running")
        self.assertEqual(reply.returncode, 3, reply.stderr)
        self.assertIn("Docker is unavailable", reply.stderr)
        self.assertNotIn("waiting", self.log.read_text())

    def test_running_vm_is_reused_until_private_socket_is_ready(self):
        self.guest.mkdir(parents=True)
        (self.guest / "lima.yaml").touch()
        reply = self.launch("start", "Running")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        events = self.log.read_text()
        self.assertNotIn("lima start", events)
        self.assertNotIn("lima create", events)
        self.assertEqual(events.count("waiting"), 1)
        self.assertTrue(events.endswith("docker version\n"))
