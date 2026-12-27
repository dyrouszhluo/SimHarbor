import argparse
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from simharbor import sandbox_project as project
from simharbor import trio_project
from simharbor.cloud_client import Client
from simharbor.errors import Failure


class LocalProjects(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.app = self.root / "Garden"
        self.plan = self.app / "sandbox.json"
        self.spec = self.root / "job.json"
        self.spec.write_text('{"kind":"ios"}')
        self.parser = argparse.ArgumentParser()
        actions = self.parser.add_subparsers(dest="action", required=True)
        project.register(actions)
        run = actions.add_parser("run")
        project.add_project_arguments(run)
        run.add_argument("--offline", action="store_true")
        run.add_argument("--workspace")
        run.add_argument("--at")
        for guard in (
            patch.dict(
                os.environ, {"HOME": str(self.root), "SIMHARBOR_HOME": str(self.root / "data")}, clear=True
            ),
            patch("subprocess.Popen", side_effect=AssertionError("unexpected host command")),
            patch("socket.create_connection", side_effect=AssertionError("unexpected network")),
        ):
            guard.start()
            self.addCleanup(guard.stop)

    def args(self, *args):
        return self.parser.parse_args(list(map(str, args)))

    def check(self, *args):
        return project.handle(self.args("check", "-p", self.app, *args))

    def test_new_plan_is_atomic_and_matches_the_actual_bundle(self):
        with patch.object(project, "STARTERS", self.root), self.assertRaises(Failure):
            project.handle(self.args("new", self.app))
        self.assertFalse(self.app.exists())
        result = project.handle(self.args("new", self.app, "--name", "Sprout", "--bundle", "org.demo.sprout"))
        self.assertEqual(Path(result["plan"]), self.plan)
        plan = json.loads(self.plan.read_text())
        self.assertEqual(plan["version"], 1)
        self.assertEqual([j.get("package") for j in plan["jobs"]], [None, "org.demo.sprout", "org.demo.sprout"])
        for job in plan["jobs"]:
            starter = json.loads((project.STARTERS / (job["kind"] + "-starter.json")).read_text())
            self.assertEqual(job["steps"], starter["steps"])
        summary = self.check()
        self.assertEqual(summary["sharedSha256"], result["sha256"])
        self.assertEqual(summary["jobs"]["harmony"]["assertions"], 2)
        self.assertEqual(summary["platforms"], ["ios", "android", "harmony"])
        self.assertFalse((self.root / "data").exists())
        with self.assertRaises(Failure):
            project.handle(self.args("new", self.app))

    def test_shared_changes_require_sync_and_all_published_copies(self):
        project.handle(self.args("new", self.app))
        before = self.check()
        script = self.app / "shared/app.js"
        script.write_text(script.read_text() + "\n// revision two")
        sync = self.args("sync", "-p", self.app)
        with self.assertRaisesRegex(Failure, "sync") as error:
            self.check()
        self.assertEqual(error.exception.code, "ASSETS_STALE")
        self.assertEqual(project.handle(sync)["changed"], list(trio_project.TARGETS))
        self.assertNotEqual(before["sharedSha256"], self.check()["sharedSha256"])
        self.assertEqual(project.handle(sync)["changed"], [])
        for path in ("shared/index.html", "trio.lock.json", str(trio_project.TARGETS["ios"])):
            with self.subTest(path=path), self.assertRaisesRegex(Failure, "sync"):
                self.check("--exclude", path)
        copy = self.app / trio_project.TARGETS["ios"]
        copy.write_text("manual edit")
        with self.assertRaises(Failure):
            project.handle(sync)
        self.assertEqual(copy.read_text(), "manual edit")

    def test_filtered_preview_matches_immutable_publish_input(self):
        self.app.mkdir()
        source = self.app / "private-name.swift"
        source.write_text("reviewed source")
        source.chmod(0o600)
        for path in ("build/a", ".env", "module/oh_modules/unused", "local.properties", "private/user"):
            file = self.app / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("excluded")
        options = ("--spec", self.spec, "--exclude", "private/**")
        original = self.check(*options)
        self.assertNotIn("private-name", str(original))
        self.assertNotIn("reviewed source", str(original))
        args = self.args("check", "-p", self.app, *options, "--files")
        entries, summary = project.prepare(args, project.specs(args))
        self.assertEqual(summary["digest"], original["digest"])
        self.assertEqual(summary["fileCount"], 1)
        self.assertEqual(summary["files"][0]["path"], source.name)
        self.assertFalse(summary["files"][0]["executable"])
        source.chmod(0o700)
        self.assertNotEqual(self.check(*options)["digest"], summary["digest"])
        source.write_text("changed after review")
        client = Mock()
        client.call.side_effect = [{"missing": []}, {"revision": "a" * 32}]
        Client.publish(client, "sample", entries)
        digest = hashlib.sha256(b"reviewed source").hexdigest()
        self.assertEqual(client.call.call_args.kwargs["files"], {source.name: [digest, 15, False]})

    def test_normalized_jobs_platform_and_offline_are_bound_to_digest(self):
        self.app.mkdir()
        (self.app / "source").write_text("fixed")
        plan = self.root / "jobs.json"
        plan.write_text(
            '{"version":1,"jobs":[{"kind":"android","package":"a.b"},{"profile":"xcode","kind":"ios"}]}'
        )
        one = self.check("--spec", self.spec)
        self.assertEqual(self.check("--plan", plan, "--platform", "ios")["digest"], one["digest"])
        both = self.check("--plan", plan)
        self.assertNotEqual(both["digest"], one["digest"])
        offline = self.check("--plan", plan, "--offline")
        self.assertTrue(offline["jobs"]["android"]["offline"])
        self.assertNotEqual(offline["digest"], both["digest"])
        for extra in (("--platform", "android"), ("--offline",), ("--spec", self.spec)):
            with self.assertRaises(Failure):
                self.check("--spec", self.spec, *extra)

    def test_invalid_plans_and_unselected_non_native_jobs_cannot_run(self):
        self.app.mkdir()
        for data in (
            '{"version":true,"jobs":[{"kind":"ios"}]}',
            '{"version":1,"jobs":[{"kind":"ios"},{"kind":"exec","argv":["echo"]}]}',
            '{"version":1,"jobs":[{"kind":"ios","suite":"cutleaf-v1"}]}',
            '{"version":1,"jobs":[{"kind":"ios"},{"kind":"ios"}]}',
            '{"version":1,"jobs":[],"jobs":[{"kind":"ios"}]}',
        ):
            self.plan.write_text(data)
            with self.assertRaises(Failure):
                self.check("--platform", "ios")
        remote = ("run", "--workspace", "demo", "--at", "a" * 32)
        with self.assertRaises(Failure):
            project.specs(self.args(*remote))
        self.assertEqual(list(project.specs(self.args(*remote, "--spec", self.spec))), ["ios"])

    def test_no_links_or_private_connection_profiles(self):
        self.app.mkdir()
        self.plan.symlink_to(self.spec)
        with self.assertRaises(Failure):
            self.check()
        with self.assertRaises(Failure):
            self.check("--spec", self.spec)
        self.plan.unlink()
        alias = self.root / "alias"
        alias.symlink_to(self.app, target_is_directory=True)
        with self.assertRaisesRegex(Failure, "local project directory"):
            project.handle(self.args("sync", "-p", alias))
        (self.app / "settings").write_text(json.dumps({"url": "unused", "role": "agent", "token": "x" * 43}))
        with self.assertRaises(Failure) as caught:
            self.check("--spec", self.spec)
        self.assertEqual(caught.exception.code, "PRIVATE_PROFILE")
        self.assertNotIn("x" * 43, str(caught.exception.public()))
