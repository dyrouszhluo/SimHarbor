import hashlib
import os
from pathlib import Path
from unittest.mock import patch

from simharbor import cli, devices, ios_files, runtime
from simharbor.contract import OPS
from tests.base import Case


class IOSFilesTests(Case):
    def setUp(self):
        super().setUp()
        self.state["installed"] = {"bundleId": "dev.example.test"}
        devices.save(self.state)
        self.parser = cli.parser()
        udid = self.state["udid"]
        self.data = self.root / "CoreSimulator" / udid / "data/Containers/Data/Application/app"
        self.docs = self.data / "Documents"
        for name in ("Documents/Sub", "tmp", "Library/Caches"):
            (self.data / name).mkdir(parents=True)
        self.source = self.root / "input file"
        self.source.write_bytes(b"hello\x00world")
        self.digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.output = self.root / "copy"
        self.device = {"name": self.state["label"], "state": "Booted"}
        for mock in (
            patch.object(devices, "inventory", return_value={udid: self.device}),
            patch.object(runtime, "sim", return_value=str(self.data)),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def call(self, *args):
        parsed = self.parser.parse_args(["files", "alpha", *map(str, args)])
        return cli.handle(parsed, [])

    def test_default_read_only_and_one_level(self):
        (self.docs / "a").write_text("text")
        (self.docs / "Sub/b").write_text("nested")
        for name in ("AppLoopRuntime", "AppLoopGATT", ".private"):
            (self.docs / name).mkdir()
        result = self.call()
        self.assertEqual(result, self.call("list", "Documents"))
        self.assertEqual(result["bundleId"], "dev.example.test")
        self.assertEqual(
            result["entries"],
            [{"kind": "directory", "path": "Documents/Sub"}, {"kind": "file", "path": "Documents/a", "bytes": 4}],
        )
        self.assertEqual(self.call("list", "Documents/Sub")["entries"][0]["path"], "Documents/Sub/b")
        self.assertFalse(result["truncated"])
        with patch.object(ios_files, "ENTRIES", 1):
            self.assertTrue(self.call()["truncated"])
        self.assertFalse(any(key.startswith("files.") for key in OPS))
        runtime.sim.assert_called_with("get_app_container", self.state["udid"], "dev.example.test", "data")

    def test_round_trip_and_delete_only_selected_file(self):
        for i, path in enumerate(("Documents/Sub/demo 1", "Library/Caches/缓存", "tmp/payload")):
            posted = self.call("put", self.source, path)
            self.assertEqual(posted["sha256"], self.digest)
            self.assertEqual(posted["bytes"], self.source.stat().st_size)
            local = self.root / f"saved-{i}"
            pulled = self.call("get", path, local)
            self.assertEqual(pulled["sha256"], self.digest)
            self.assertEqual(local.read_bytes(), self.source.read_bytes())
            removed = self.call("remove", path, "--sha256", posted["sha256"].upper())
            self.assertTrue(removed["removed"])
            self.assertFalse((self.data / path).exists())
            self.assertTrue((self.data / path).parent.exists())
            self.assertTrue(self.source.exists())

    def test_existing_outputs_never_replaced(self):
        (self.docs / "photo").write_bytes(b"original")
        self.output.write_bytes(b"other")
        self.raises("ALREADY_EXISTS", self.call, "get", "Documents/photo", self.output)
        self.raises("ALREADY_EXISTS", self.call, "put", self.source, "Documents/photo")
        self.assertEqual(self.output.read_bytes(), b"other")
        self.assertEqual((self.docs / "photo").read_bytes(), b"original")
        self.assertFalse(list(self.docs.glob(".harbor-*")))
        self.assertFalse(list(self.root.glob(".harbor-*")))

    def test_late_arrival(self):
        move = ios_files.move

        def race(folder, src, dst):
            (self.docs / "new").write_bytes(b"concurrent")
            move(folder, src, dst)

        with patch.object(ios_files, "move", side_effect=race):
            self.raises("ALREADY_EXISTS", self.call, "put", self.source, "Documents/new")
        self.assertEqual((self.docs / "new").read_bytes(), b"concurrent")
        self.assertFalse(list(self.docs.glob(".harbor-*")))

    def test_stale_digest_and_directory(self):
        path = self.docs / "target"
        path.write_bytes(b"edited")
        self.raises("INVALID_ARGUMENT", self.call, "remove", "Documents/target", "--sha256", "wrong")
        self.raises("DIGEST_MISMATCH", self.call, "remove", "Documents/target", "--sha256", self.digest)
        self.raises("INVALID_ARGUMENT", self.call, "remove", "Documents/Sub", "--sha256", self.digest)
        self.assertEqual(path.read_bytes(), b"edited")
        self.assertTrue((self.docs / "Sub").is_dir())

    def test_replacement_between_digest_and_remove_is_restored(self):
        dest = self.docs / "first"
        dest.write_bytes(self.source.read_bytes())
        move = ios_files.move

        def race(folder, src, dst):
            if src == "first":
                dest.rename(self.docs / "retained")
                dest.write_bytes(b"replacement")
            move(folder, src, dst)

        with patch.object(ios_files, "move", side_effect=race):
            self.raises("FILE_CHANGED", self.call, "remove", "Documents/first", "--sha256", self.digest)
        self.assertEqual(dest.read_bytes(), b"replacement")
        self.assertEqual((self.docs / "retained").read_bytes(), self.source.read_bytes())

    def test_path_limits_and_reserved_mailboxes(self):
        for bad in (
            "",
            "/Documents/a",
            "Documents/",
            "Documents",
            "Library/Caches",
            "Documents//x",
            "Documents/./x",
            "tmp/../foo",
            "Library/Preferences/x",
            "Keychains/foo",
            "Documents/.dot",
            "tmp/a\n",
            "tmp/a\\b",
            "Documents/apploopruntime/request.json",
            "Documents/AppLoopGATT/x",
            "tmp/" + "/".join(["x"] * 12),
            "tmp/" + "x" * 1021,
        ):
            self.raises("INVALID_ARGUMENT", self.call, "put", self.source, bad)
        runtime.sim.assert_not_called()

    def test_recovery_never_clobbers_new_arrival(self):
        dest = self.docs / "busy"
        dest.write_bytes(self.source.read_bytes())
        move = ios_files.move

        def race(folder, src, dst):
            move(folder, src, dst)
            if src == "busy":
                (self.docs / dst).write_bytes(b"revised")
                dest.write_bytes(b"new")

        with patch.object(ios_files, "move", side_effect=race):
            error = self.raises("FILE_REVIEW", self.call, "remove", "Documents/busy", "--sha256", self.digest)
        self.assertEqual(dest.read_bytes(), b"new")
        self.assertEqual((self.docs / error.details["recovery"]).read_bytes(), b"revised")

    def test_source_changes_during_read(self):
        metadata = ios_files.metadata

        def race(folder, name):
            info = metadata(folder, name)
            if name == self.source.name:
                self.source.write_bytes(b"changed")
            return info

        with patch.object(ios_files, "metadata", side_effect=race):
            self.raises("FILE_CHANGED", self.call, "put", self.source, "tmp/result")
        self.assertFalse((self.data / "tmp/result").exists())

    def test_no_special_files_symlinks_or_hardlinks(self):
        (self.docs / "sym").symlink_to(self.source)
        (self.docs / "Sub" / "escape").symlink_to(self.root)
        os.link(self.source, self.docs / "hard")
        os.mkfifo(self.docs / "pipe")
        self.assertEqual([x["path"] for x in self.call()["entries"]], ["Documents/Sub"])
        for bad in ("sym", "hard", "pipe"):
            self.raises("INVALID_ARGUMENT", self.call, "get", "Documents/" + bad, self.output)
            self.raises("INVALID_ARGUMENT", self.call, "remove", "Documents/" + bad, "--sha256", self.digest)
        self.raises("FILE_UNAVAILABLE", self.call, "list", "Documents/Sub/escape")
        self.raises("FILE_UNAVAILABLE", self.call, "put", self.source, "Documents/Sub/escape/forbidden")
        self.assertFalse((self.root / "forbidden").exists())
        self.assertFalse(self.output.exists())
        self.assertTrue((self.docs / "sym").is_symlink())

    def test_no_host_alias_or_system_path(self):
        (self.root / "alias").symlink_to(self.source)
        (self.root / "link").symlink_to(self.docs)
        self.raises("INVALID_ARGUMENT", self.call, "put", self.root / "alias", "Documents/x")
        self.raises("FILE_UNAVAILABLE", self.call, "put", self.root / "link/y", "Documents/x")
        for bad in (
            "/etc/passwd",
            self.root / "../secret",
            Path.home() / ".ssh/id_rsa",
            self.data / "Library/Preferences/x",
            self.root / "local/instances/state.json",
        ):
            self.raises("INVALID_ARGUMENT", self.call, "put", bad, "Documents/x")
        self.assertFalse((self.docs / "x").exists())

    def test_reject_missing_or_different_device_and_missing_app(self):
        self.device["state"] = "Shutdown"
        self.raises("NOT_BOOTED", self.call)
        self.device["name"] = "Other"
        self.raises("OWNERSHIP_MISMATCH", self.call)
        self.device.update(state="Booted", name=self.state["label"])
        runtime.sim.return_value = str(self.root)
        self.raises("TARGET_MISMATCH", self.call)
        self.state.pop("installed")
        devices.save(self.state)
        self.raises("NO_APP", self.call)

    def test_size_limits_and_missing_directory(self):
        with patch.object(ios_files, "LIMIT", 2):
            self.raises("INVALID_ARGUMENT", self.call, "put", self.source, "tmp/new")
        self.assertFalse((self.data / "tmp/new").exists())
        self.raises("FILE_UNAVAILABLE", self.call, "put", self.source, "tmp/missing/new")
        self.assertFalse((self.data / "tmp/missing").exists())
