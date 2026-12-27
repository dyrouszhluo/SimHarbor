"""Deployment invariants independent of a Docker installation."""

import os
import re
from pathlib import Path
from unittest.mock import patch

from simharbor import cloud_lab
from simharbor.cloud_client import Client
from simharbor.common import encode
from tests.base import Case


class DockerCloud(Case):
    def setUp(self):
        super().setUp()
        self.dir = self.root / "docker"
        self.dir.mkdir(mode=0o700)
        override = patch.dict(os.environ, SIMHARBOR_CLOUD_HOME=str(self.dir))
        override.start()
        self.addCleanup(override.stop)
        self.client = Client(cloud_lab._profile(7439))
        self.cluster = cloud_lab.Cluster(self.client)
        self.cluster.image = "sha256:" + "f" * 64

    def test_runtime_mounts_and_port_belong_to_the_correct_role(self):
        cluster = self.cluster
        for mode in ("bootstrap", "seed", "backup", "restore", "serve", "worker"):
            worker = mode in ("worker", "seed")
            daemon = mode in ("worker", "serve")
            volume = "personal-worker-volume" if worker else cluster.data
            target = "profile" if worker else "data"
            command = cluster._command(mode, volume, target, name="daemon" if daemon else None)
            self.assertIn("--read-only", command)
            self.assertIn("--user=65532:65532", command)
            self.assertIn("--cap-drop=ALL", command)
            self.assertIn("--security-opt=no-new-privileges", command)
            self.assertNotIn(self.client.profile["token"], repr(command))
            self.assertNotIn("docker.sock", repr(command))
            self.assertEqual(command.count("--mount"), 1)
            source = command[command.index("--mount") + 1]
            self.assertEqual(
                source, f"type=volume,src={volume},dst=/{target}" + (",readonly" if mode == "worker" else "")
            )
            if not daemon:
                self.assertIn("--network=none", command)
                self.assertIn("--log-driver=none", command)
            self.assertEqual("--publish" in command, mode == "serve")
            if mode == "serve":
                self.assertEqual(command[command.index("--publish") + 1], "127.0.0.1:7439:8080")

    def test_foreign_resources_are_never_removed_or_reused(self):
        wrong = encode({cloud_lab.LABEL: "foreign"})
        with patch.object(cloud_lab, "_docker", return_value=wrong) as docker:
            self.raises("FOREIGN_RESOURCE", self.cluster._remove, self.cluster.server)
            self.raises("FOREIGN_RESOURCE", self.cluster._volume, self.cluster.data)
            self.raises("FOREIGN_RESOURCE", self.cluster._inspect, "network", self.cluster.net)
            self.assertTrue(all(call.args[1] == "inspect" for call in docker.call_args_list))

    def test_build_sends_only_listed_modules_and_dockerfile(self):
        marker = self.dir / "owner.json"
        marker.write_text("private")
        image = "sha256:" + "5" * 64

        def fake(cmd, *args, **kwargs):
            if cmd == "image":
                return None
            self.assertEqual(cmd, "build")
            root = Path(kwargs["cwd"])
            files = {str(f.relative_to(root)) for f in root.rglob("*") if f.is_file()}
            self.assertEqual(files, {"Dockerfile", *(f"simharbor/{k}.py" for k in cloud_lab.PAYLOAD)})
            self.assertTrue(all(re.fullmatch(r"([a-z_]+)", k) for k in cloud_lab.PAYLOAD))
            Path(args[args.index("--iidfile") + 1]).write_text(image)

        with patch.object(cloud_lab, "_docker", side_effect=fake):
            self.assertEqual(cloud_lab.build(), image)
        self.assertEqual(list(self.dir.iterdir()), [marker])

    def test_bad_port_or_capacity_cannot_start_the_engine(self):
        with patch.object(cloud_lab, "engine") as start:
            for port, count in [(80, 2), (65536, 2), (7439, -1), (7439, 9)]:
                self.raises("INVALID_ARGUMENT", cloud_lab.manage, "up", port, count)
            start.assert_not_called()
            self.assertFalse(cloud_lab.owner_file().exists())

    def test_stop_cleans_orphaned_worker_profiles_but_never_the_data_volume(self):
        c = self.cluster
        private = c.prefix + "-inspect-2-profile"

        def inspect(kind, name):
            return kind == "volume" and name == private

        with (
            patch.object(c, "_inspect", side_effect=inspect),
            patch.object(c, "_workers", return_value=set()),
            patch.object(c, "_profiles", return_value={2}),
            patch.object(cloud_lab, "_docker") as docker,
        ):
            self.assertEqual(c.down(), {"running": False, "retainedVolume": c.data})
        docker.assert_called_once_with("volume", "rm", private)
