"""Offline tests for deployment selection. Every engine request is intercepted."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from simharbor import cloud_engine, cloud_lab
from simharbor.cloud_client import load_profile, write_profile
from simharbor.common import encode
from simharbor.errors import Failure


class DeploymentEngine(unittest.TestCase):
    real_up = staticmethod(cloud_lab.Cluster.up)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sh-engine-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.checkout = self.home / "source"
        self.cloud = self.home / "deployment"
        self.cloud.mkdir(mode=0o700)
        self.lab = self.home / ".simharbor-touchrig"
        self.marker = self.cloud / "engine.json"
        self.host = SimpleNamespace(platform="darwin")
        self.daemon = "daemon-1"
        self.endpoint = "unix:///run/user/501/docker.sock"
        self.calls = []
        self.replace(
            patch.dict(os.environ, HOME=str(self.home), SIMHARBOR_CLOUD_HOME=str(self.cloud), clear=True)
        )
        self.replace(patch.object(cloud_lab, "ROOT", self.checkout))
        self.replace(patch.object(cloud_engine, "sys", self.host))
        self.replace(patch.object(cloud_engine, "run", side_effect=self.command))
        self.check_port = self.replace(patch("simharbor.gateway.check_port"))
        self.docker = self.replace(patch.object(cloud_lab, "_docker", side_effect=AssertionError("Docker call")))
        self.up = self.replace(patch.object(cloud_lab.Cluster, "up", return_value={"running": True}))
        self.down = self.replace(patch.object(cloud_lab.Cluster, "down", return_value={"running": False}))

    def replace(self, override):
        self.addCleanup(override.stop)
        return override.start()

    def command(self, args, **kwargs):
        self.calls.append(args)
        if args == [self.checkout / "scripts/isolated", "start"]:
            self.vm(Path(os.environ["SIMHARBOR_ENGINE_HOME"]))
            return ""
        if args[:3] == ["docker", "context", "inspect"]:
            self.assertEqual(kwargs["env"]["DOCKER_HOST"], "")
            return self.endpoint
        self.assertEqual(args, ["docker", "info", "--format", "{{.ID}}"])
        self.assertTrue(os.environ["DOCKER_HOST"].startswith("unix:///"))
        self.assertNotIn("DOCKER_CONTEXT", os.environ)
        return self.daemon

    def failure(self, code, action):
        with self.assertRaises(Failure) as raised:
            cloud_lab.manage(action)
        self.assertEqual(raised.exception.code, code)

    @staticmethod
    def vm(root):
        folder = root / "lima/harbor"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "lima.yaml").touch()

    @staticmethod
    def cache(root):
        for file in ("bin/limactl", "bin/docker", "docker-config/cli-plugins/docker-buildx"):
            path = root / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(mode=0o700)

    def legacy(self):
        profile = cloud_lab._profile(7430)
        write_profile(cloud_lab.owner_file(), profile)
        self.docker.side_effect = None
        self.docker.return_value = encode({cloud_lab.LABEL: profile["cluster"]})

    def test_clean_install_ignores_other_labs_and_keeps_tools_across_source_moves(self):
        self.vm(self.lab)
        self.vm(self.home / ".simharbor")
        cloud_lab.manage("up")
        self.assertEqual(os.environ["SIMHARBOR_ENGINE_HOME"], str(self.cloud))
        self.assertEqual(os.environ["SIMHARBOR_ENGINE_TOOLS"], str(self.cloud / "engine-tools"))
        self.assertEqual(self.marker.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            load_profile(self.marker),
            {
                "kind": "lima",
                "root": str(self.cloud),
                "id": self.daemon,
                "pendingVolume": load_profile(cloud_lab.owner_file())["cluster"],
            },
        )
        self.cache(self.cloud / "engine-tools")
        self.calls.clear()
        del os.environ["SIMHARBOR_ENGINE_HOME"]
        with patch.object(cloud_lab, "ROOT", self.home / "new-source"):
            cloud_lab.manage("down")
        self.assertEqual(os.environ["SIMHARBOR_ENGINE_TOOLS"], str(self.cloud / "engine-tools"))
        self.assertEqual(len(self.calls), 1)
        self.down.assert_called_once_with()
        self.assertTrue(self.marker.exists())

    def test_legacy_touchrig_install_keeps_original_volume_and_checkout_tools(self):
        self.legacy()
        self.vm(self.lab)
        self.cache(self.checkout / ".tools/engine")
        cloud_lab.manage("up")
        self.check_port.assert_not_called()
        self.assertEqual(load_profile(self.marker)["root"], str(self.lab))
        self.assertEqual(os.environ["SIMHARBOR_ENGINE_TOOLS"], str(self.checkout / ".tools/engine"))
        self.assertEqual(self.docker.call_args.args[:2], ("volume", "inspect"))
        self.vm(self.cloud)
        del os.environ["SIMHARBOR_ENGINE_HOME"]
        self.calls.clear()
        cloud_lab.manage("down")
        self.assertEqual(os.environ["SIMHARBOR_ENGINE_HOME"], str(self.lab))
        self.assertEqual(len(self.calls), 1)

    def test_explicit_shared_vm_is_pinned_and_conflicting_overrides_are_refused(self):
        root = self.home / "shared"
        os.environ["SIMHARBOR_ENGINE_HOME"] = str(root)
        cloud_lab.manage("up")
        self.assertEqual(load_profile(self.marker)["root"], str(root))
        self.calls.clear()
        os.environ["SIMHARBOR_ENGINE_HOME"] = str(self.lab)
        self.failure("ENGINE_MISMATCH", "down")
        os.environ["SIMHARBOR_CLOUD_ENGINE"] = "docker"
        self.failure("ENGINE_MISMATCH", "up")
        self.assertEqual(self.calls, [])
        self.down.assert_not_called()
        self.up.assert_called_once()

    def test_missing_or_wrong_legacy_volume_never_adopts_the_current_daemon(self):
        self.legacy()
        self.vm(self.lab)
        self.docker.return_value = None
        self.failure("ENGINE_MISMATCH", "down")
        self.docker.return_value = encode({cloud_lab.LABEL: "other"})
        self.failure("FOREIGN_RESOURCE", "up")
        self.assertTrue(all(c.args[:2] == ("volume", "inspect") for c in self.docker.call_args_list))
        self.assertFalse(self.marker.exists())
        self.up.assert_not_called()
        self.down.assert_not_called()

    def test_busy_first_port_can_be_retried_on_another_port_without_a_new_home(self):
        self.check_port.side_effect = Failure("PORT_UNAVAILABLE", "Port in use.", 3)
        self.failure("PORT_UNAVAILABLE", "up")
        self.check_port.assert_called_once_with(cloud_lab.DEFAULT_PORT)
        self.assertFalse(self.calls)
        self.up.assert_not_called()
        self.assertFalse(self.marker.exists())
        self.assertFalse(cloud_lab.owner_file().exists())

        self.check_port.reset_mock(side_effect=True)
        cloud_lab.manage("up", port=7430)
        self.check_port.assert_called_once_with(7430)
        self.assertEqual(load_profile(cloud_lab.owner_file())["url"], "http://127.0.0.1:7430")
        self.up.assert_called_once()

    def test_failed_boot_leaves_no_owner_and_retries_with_the_same_new_installation(self):
        with patch.object(cloud_engine, "run", side_effect=Failure("COMMAND_FAILED", "unavailable")):
            self.failure("COMMAND_FAILED", "up")
        self.assertFalse(self.marker.exists())
        self.assertFalse(cloud_lab.owner_file().exists())
        self.up.side_effect = Failure("COMMAND_FAILED", "image unavailable")
        self.failure("COMMAND_FAILED", "up")
        original = load_profile(cloud_lab.owner_file())
        self.up.side_effect = None
        cloud_lab.manage("up")
        self.assertEqual(load_profile(cloud_lab.owner_file()), original)

    def use_real_up(self):
        self.replace(patch.object(cloud_lab.Cluster, "up", self.real_up))
        self.replace(patch.object(cloud_lab.Cluster, "_remove"))
        self.replace(patch.object(cloud_lab.Cluster, "_running", return_value=False))
        self.replace(patch.object(cloud_lab.Cluster, "_ready"))
        self.replace(patch.object(cloud_lab.Cluster, "scale"))
        self.run_container = self.replace(patch.object(cloud_lab.Cluster, "_run"))
        self.build = self.replace(patch.object(cloud_lab, "build", return_value="local-cache"))
        self.volumes = set()

        def docker(command, *args, **kwargs):
            profile = load_profile(cloud_lab.owner_file())
            key = profile["cluster"]
            if command == "volume" and args[0] == "create":
                self.volumes.add(args[-1])
                return args[-1]
            if command in ("network", "volume") and args[0] == "inspect":
                if command == "volume" and args[-1] not in self.volumes:
                    return None
                return encode({cloud_lab.LABEL: key})
            if command == "inspect":
                return encode({"simharbor-cloud-" + key + "-front": {}})
            if command == "port":
                return profile["url"].removeprefix("http://")
            raise AssertionError(command)

        self.docker.side_effect = docker

    def test_first_build_retry_then_restart_requires_original_volume(self):
        self.use_real_up()
        self.build.side_effect = Failure("COMMAND_FAILED", "unavailable")
        self.failure("COMMAND_FAILED", "up")
        owner = load_profile(cloud_lab.owner_file())
        self.assertEqual(load_profile(self.marker)["pendingVolume"], owner["cluster"])
        self.build.side_effect = None
        volume = cloud_lab.manage("up")["volume"]
        self.assertEqual(load_profile(cloud_lab.owner_file()), owner)
        self.assertEqual(load_profile(self.marker)["cluster"], owner["cluster"])
        self.assertNotIn("pendingVolume", load_profile(self.marker))
        cloud_lab.manage("down")
        self.assertEqual(cloud_lab.manage("up")["volume"], volume)
        cloud_lab.manage("down")
        self.volumes.clear()
        self.build.reset_mock()
        self.run_container.reset_mock()
        self.failure("DATA_VOLUME_MISSING", "up")
        self.assertFalse(self.volumes)
        self.build.assert_not_called()
        self.run_container.assert_not_called()

    def test_old_pin_with_owner_cannot_silently_start_empty(self):
        self.use_real_up()
        self.vm(self.cloud)
        write_profile(cloud_lab.owner_file(), cloud_lab._profile(7430))
        write_profile(self.marker, {"kind": "lima", "root": str(self.cloud), "id": self.daemon})
        self.failure("DATA_VOLUME_MISSING", "up")
        self.build.assert_not_called()
        self.assertFalse(self.volumes)

    def test_established_deployment_requires_original_owner_cluster(self):
        self.use_real_up()
        cloud_lab.manage("up")
        self.docker.reset_mock()
        cloud_lab.owner_file().unlink()
        self.failure("OWNER_MISMATCH", "up")
        self.assertFalse(cloud_lab.owner_file().exists())
        write_profile(cloud_lab.owner_file(), cloud_lab._profile(7430))
        for action in ("up", "down", "scale"):
            self.failure("OWNER_MISMATCH", action)
        self.docker.assert_not_called()

    def test_moved_checkout_can_stop_explicit_private_vm_without_installing(self):
        # Exercise the shell launcher with a fake uname and limactl only.
        script = self.checkout / "scripts/isolated"
        script.parent.mkdir(parents=True)
        shutil.copy2(Path(__file__).resolve().parents[1] / "scripts/isolated", script)
        self.vm(self.cloud)
        tools = self.cloud / "engine-tools"
        self.cache(tools)
        uname = tools / "bin/uname"
        uname.write_text('#!/bin/sh\nif [ "$1" = "-s" ]; then echo Darwin; else echo arm64; fi\n')
        uname.chmod(0o700)
        (tools / "bin/limactl").write_text('#!/bin/sh\necho "$LIMA_HOME $*"\n')
        result = subprocess.run(
            [script, "stop"],
            env={
                "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.defpath)),
                "HOME": str(self.home),
                "SIMHARBOR_ENGINE_HOME": str(self.cloud),
            },
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.stdout.strip(), f"{self.cloud}/lima stop harbor")
        self.assertFalse((self.checkout / ".tools").exists())

    def test_missing_vm_cannot_be_replaced_implicitly(self):
        self.legacy()
        for action in ("down", "up", "scale"):
            self.failure("ENGINE_MISSING", action)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.marker.exists())

    def test_context_is_resolved_once_even_if_host_environment_disagrees(self):
        os.environ.update(
            SIMHARBOR_CLOUD_ENGINE="docker",
            DOCKER_CONTEXT="desktop-linux",
            DOCKER_HOST="ssh://unrelated",
            BUILDKIT_HOST="tcp://unrelated",
            BUILDX_BUILDER="unrelated",
        )
        cloud_lab.manage("up")
        self.assertEqual(self.calls[0][:3], ["docker", "context", "inspect"])
        self.assertEqual(os.environ["DOCKER_HOST"], self.endpoint)
        self.assertNotIn("BUILDKIT_HOST", os.environ)
        self.assertNotIn("BUILDX_BUILDER", os.environ)
        self.assertEqual(
            load_profile(self.marker),
            {
                "kind": "docker",
                "id": self.daemon,
                "pendingVolume": load_profile(cloud_lab.owner_file())["cluster"],
            },
        )
        del os.environ["SIMHARBOR_CLOUD_ENGINE"]
        cloud_lab.manage("down")
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(os.environ["SIMHARBOR_CLOUD_ENGINE"], "docker")

    def test_remote_host_or_remote_context_never_gets_a_daemon_request(self):
        self.host.platform = "linux"
        for host in ("tcp://example.invalid:2375", "ssh://example.invalid", "unix://host/path"):
            os.environ["DOCKER_HOST"] = host
            self.failure("LOCAL_DOCKER_REQUIRED", "up")
        self.assertEqual(self.calls, [])
        del os.environ["DOCKER_HOST"]
        self.endpoint = "ssh://example.invalid"
        self.failure("LOCAL_DOCKER_REQUIRED", "up")
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.marker.exists())
        self.assertFalse(cloud_lab.owner_file().exists())
        self.up.assert_not_called()

    def test_same_socket_different_daemon_cannot_change_or_remove_any_resources(self):
        self.host.platform = "linux"
        os.environ["DOCKER_HOST"] = self.endpoint
        cloud_lab.manage("up")
        self.daemon = "daemon-2"
        for action in ("up", "down", "scale"):
            self.failure("ENGINE_MISMATCH", action)
        self.assertEqual(load_profile(self.marker)["id"], "daemon-1")
        self.docker.assert_not_called()
        self.up.assert_called_once()
        self.down.assert_not_called()

    def test_restore_binds_the_target_only_after_a_valid_archive(self):
        self.host.platform = "linux"
        archive = self.home / "snapshot"
        archive.write_bytes(b"test")
        archive.chmod(0o600)
        with (
            patch("simharbor.gateway.check_port"),
            patch.object(cloud_lab, "build", return_value="local-cache"),
            patch.object(cloud_lab.Cluster, "_volume"),
            patch.object(cloud_lab.Cluster, "_inspect", return_value=False),
            patch.object(cloud_lab.Cluster, "_run"),
            patch.object(cloud_lab.Cluster, "archive") as transfer,
        ):
            transfer.side_effect = Failure("INVALID_BACKUP", "invalid archive")
            with self.assertRaises(Failure):
                cloud_lab.restore(archive, 7431)
            self.assertFalse(self.marker.exists())
            transfer.side_effect = None
            transfer.return_value = {}

            def fail_owner(path, *args, **kwargs):
                if path == cloud_lab.owner_file():
                    raise OSError("write interrupted")
                return write_profile(path, *args, **kwargs)

            with patch.object(cloud_lab, "write_profile", side_effect=fail_owner):
                with self.assertRaises(OSError):
                    cloud_lab.restore(archive, 7431)
            self.assertFalse(self.marker.exists())
            self.assertFalse(cloud_lab.owner_file().exists())
            cloud_lab.restore(archive, 7431)
        self.assertTrue(cloud_lab.owner_file().exists())
        self.assertEqual(
            load_profile(self.marker),
            {
                "kind": "docker",
                "id": self.daemon,
                "cluster": load_profile(cloud_lab.owner_file())["cluster"],
            },
        )

        self.use_real_up()
        self.failure("DATA_VOLUME_MISSING", "up")
        self.build.assert_not_called()

    def test_invalid_engine_marker_fails_closed(self):
        for value in ({}, {"kind": "lima", "root": "relative", "id": "bad"}):
            write_profile(self.marker, value, exclusive=False)
            self.failure("INVALID_ARGUMENT", "up")
        self.assertFalse(self.calls)
        self.assertFalse(cloud_lab.owner_file().exists())
