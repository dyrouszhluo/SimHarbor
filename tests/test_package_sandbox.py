import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("git"), "Git required to create test snapshots")
class PackageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.repo = self.home / "fixture"
        self.repo.mkdir()
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "-q")
        (self.repo / "scripts").mkdir()
        self.script = self.repo / "scripts/package-sandbox"
        shutil.copy(ROOT / "scripts/package-sandbox", self.script)
        self.out = self.home / "release.tar.gz"

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, env=self.env, text=True).strip()

    def package(self, *args, fail=False):
        result = subprocess.run(
            [sys.executable, "-B", self.script, "--out", self.out, *args],
            cwd=self.home,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 2 if fail else 0, result.stderr)
        if fail:
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(result.stdout)
        else:
            return json.loads(result.stdout)

    def test_relocated_snapshot_uses_git_modes_and_bytes_without_git_at_runtime(self):
        shutil.copy(ROOT / "scripts/sandbox", self.repo / "scripts")
        (self.repo / "simharbor").mkdir()
        for source in (ROOT / "simharbor").glob("*.py"):
            shutil.copy(source, self.repo / "simharbor")
        self.git(
            "update-index",
            "--add",
            "scripts/sandbox",
            *(str(p.relative_to(self.repo)) for p in (self.repo / "simharbor").glob("*.py")),
        )
        tree = self.git("write-tree")
        commit = self.git(
            "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit-tree", tree, "-m", "fixture"
        )
        self.git("update-ref", "HEAD", commit)
        result = self.package()
        data = self.out.read_bytes()
        self.assertEqual(result, {"tree": tree, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})

        (self.repo / ".git/info").mkdir(exist_ok=True)
        (self.repo / ".git/info/attributes").write_text("scripts/sandbox export-ignore\n")
        self.git("config", "tar.umask", "077")
        (self.repo / "owner.json").write_text("untracked")
        (self.repo / "scripts/sandbox").write_text("staged")
        self.git("update-index", "scripts/sandbox")
        staged = self.git("write-tree")
        (self.repo / "scripts/sandbox").write_text("dirty")
        for name, args in (("default", []), ("pinned", ["--ref", commit])):
            self.out = self.home / f"{name}.tar.gz"
            self.assertEqual(self.package(*args), result)
            self.assertEqual(self.out.read_bytes(), data)

        relocated = self.home / "moved"
        with tarfile.open(self.out) as tar:
            for member in tar:
                self.assertTrue(member.isfile() and member.name.startswith("SimHarbor/"))
                self.assertNotIn("..", member.name.split("/"))
                self.assertEqual((member.uid, member.gid, member.mtime), (0, 0, 0))
                tar.extract(member, relocated)
        root = relocated / "SimHarbor"
        self.assertEqual({p.name for p in root.iterdir()}, {"scripts", "simharbor"})
        launcher = root / "scripts/sandbox"
        self.assertTrue(os.access(launcher, os.X_OK))
        subprocess.run(
            [sys.executable, "-B", launcher, "--help"],
            cwd=relocated,
            env={**self.env, "PATH": str(relocated)},
            stdout=subprocess.DEVNULL,
            check=True,
        )
        self.out = self.home / "staged.tar.gz"
        self.assertEqual(self.package("--ref", staged)["tree"], staged)
        with tarfile.open(self.out) as tar:
            self.assertEqual(tar.extractfile("SimHarbor/scripts/sandbox").read(), b"staged")

    def test_rejects_links_private_paths_and_bad_revisions(self):
        for name in ("link", "owner.json", ".env.local"):
            file = self.repo / name
            if name == "link":
                file.symlink_to("../outside")
            else:
                file.touch()
            self.git("update-index", "--add", name)
            self.package("--ref", self.git("write-tree"), fail=True)
            self.assertFalse(self.out.exists())
            self.git("update-index", "--force-remove", name)
        for ref in ("--help", "HEAD", "0" * 40, self.git("hash-object", "-w", "owner.json")):
            self.package("--ref", ref, fail=True)
            self.assertFalse(self.out.exists())

    def test_never_overwrites_existing_file_or_broken_symlink(self):
        self.git("update-index", "--add", "scripts/package-sandbox")
        tree = self.git("write-tree")
        self.out.write_bytes(b"keep")
        self.package("--ref", tree, fail=True)
        self.assertEqual(self.out.read_bytes(), b"keep")
        self.out.unlink()
        self.out.symlink_to("missing")
        self.package("--ref", tree, fail=True)
        self.assertTrue(self.out.is_symlink())
        self.assertFalse(self.out.exists())
