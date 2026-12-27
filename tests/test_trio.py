import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from simharbor import cli, trio, trio_journey, trio_report, trio_runner
from simharbor.common import home
from simharbor.errors import Failure
from simharbor.host import ROOT
from simharbor.pngcodec import write_png
from simharbor.trio_project import ARCHIVE_ENTRIES, TARGETS, Project, digest, generate, pack


class TrioBase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        env = mock.patch.dict(os.environ, SIMHARBOR_HOME=str(self.root / "data"))
        env.start()
        self.addCleanup(env.stop)
        self.app = self.root / "Daybook"

    def command(self, *args, code=0):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "harbor"), "trio", *map(str, args)],
            capture_output=True,
            text=True,
            timeout=25,
        )
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def invoke(self, *args, code=0):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            value = cli.main(["trio", *map(str, args)])
        self.assertEqual(value, code, buf.getvalue())
        return json.loads(buf.getvalue())


class SharedProject(TrioBase):
    def test_cli_packages_one_inline_payload_in_all_shells(self):
        created = self.command("new", self.app, "--bundle", "org.sample.ledger")["data"]
        self.assertEqual(created["bundle"], "org.sample.ledger")
        raw = pack(self.app)
        self.assertIn(b"data:font/woff2;base64,", raw)
        self.assertNotIn(b"__APP__", raw)
        self.assertNotIn(b'src="app.js"', raw)
        self.assertNotIn(b'href="style.css"', raw)
        for dest in TARGETS.values():
            self.assertEqual((self.app / dest).read_bytes(), raw)
        self.assertEqual(self.command("check", self.app)["data"]["source"], digest(raw))
        self.assertIn("org.sample.ledger", (self.app / "android/app/build.gradle").read_text())
        self.assertIn("org.sample.ledger", (self.app / "harmony/AppScope/app.json5").read_text())
        self.assertIn("org.sample.ledger", (self.app / "ios/simharbor.json").read_text())
        self.assertTrue((self.app / "ios/BUILD.bazel").exists())
        self.assertTrue((self.app / "shared/Manrope-LICENSE.txt").exists())
        self.assertEqual(self.command("new", self.app, code=2)["error"]["code"], "ALREADY_EXISTS")

    def test_read_only_templates_generate_an_editable_project(self):
        release = self.root / "release"
        templates = release / "templates"
        shutil.copytree(ROOT / "templates", templates)
        launcher = templates / "Trio/android/gradlew"
        launcher.parent.chmod(0o700)
        launcher.write_text("#!/bin/sh\n")
        for path in [templates, *templates.rglob("*")]:
            if path.is_dir():
                self.addCleanup(path.chmod, 0o700)
            path.chmod(0o555 if path.is_dir() or path == launcher else 0o444)

        with (
            mock.patch("simharbor.trio_project.BASE", templates / "Trio"),
            mock.patch("simharbor.harmony.ROOT", release),
            mock.patch("simharbor.scaffold.ROOT", release),
        ):
            generate(self.app, template="blank")

        for path in self.app.rglob("*"):
            self.assertTrue(path.stat().st_mode & 0o200, path)
        self.assertEqual((self.app / "android/gradlew").stat().st_mode & 0o111, 0o111)
        self.assertFalse((self.app / "android/app/build.gradle").stat().st_mode & 0o111)
        page = self.app / "shared/index.html"
        page.write_text(page.read_text().replace("Daybook", "Edited"))
        self.assertEqual(Project.load(self.app).sync()["changed"], list(TARGETS))
        for path in templates.rglob("*"):
            self.assertFalse(path.stat().st_mode & 0o222, path)
        self.assertEqual(
            (templates / "Trio/shared/index.html").read_bytes(),
            (ROOT / "templates/Trio/shared/index.html").read_bytes(),
        )

    def test_template_link_is_not_followed_or_published(self):
        shared = self.root / "shared"
        shared.mkdir()
        (shared / "index.html").symlink_to(ROOT / "templates/Trio/shared/index.html")
        with (
            mock.patch("simharbor.trio_project.BASE", self.root),
            self.assertRaisesRegex(Failure, "regular template file"),
        ):
            generate(self.app)
        self.assertFalse(self.app.exists())

    def test_revision_drift_sync_and_idempotency(self):
        generate(self.app, name="Track", template="blank")
        page = self.app / "shared/index.html"
        self.assertIn("<title>Track</title>", page.read_text())
        page.write_text(page.read_text().replace("Track", "Test"))
        result = self.command("check", self.app, code=1)["data"]
        self.assertEqual(result["stale"], list(TARGETS))
        self.assertEqual(self.command("build", self.app, code=1)["error"]["code"], "ASSETS_STALE")
        self.assertEqual(self.command("sync", self.app)["data"]["changed"], list(TARGETS))
        before = (self.app / TARGETS["harmony"]).stat().st_mtime_ns
        self.assertEqual(Project.load(self.app).sync()["changed"], [])
        self.assertEqual((self.app / TARGETS["harmony"]).stat().st_mtime_ns, before)
        (self.app / TARGETS["ios"]).unlink()
        self.assertEqual(Project.load(self.app).sync()["changed"], ["ios"])

    def test_hand_edits_are_never_overwritten_or_partially_applied(self):
        generate(self.app)
        project = Project.load(self.app)
        android = self.app / TARGETS["android"]
        android.write_text("edited")
        js = self.app / "shared/app.js"
        js.write_text(js.read_text() + "\n// New version")
        old = (self.app / TARGETS["ios"]).read_bytes()
        self.assertEqual(project.sync(check=True)["conflicts"], ["android"])
        with self.assertRaisesRegex(Failure, "generated copy"):
            project.sync()
        self.assertEqual(android.read_text(), "edited")
        self.assertEqual((self.app / TARGETS["ios"]).read_bytes(), old)

    def test_deny_redirected_inputs_and_outputs(self):
        generate(self.app)
        project = Project.load(self.app)
        output = self.app / TARGETS["harmony"]
        backup = self.root / "outside"
        output.parent.rename(backup)
        output.parent.symlink_to(backup, target_is_directory=True)
        with self.assertRaisesRegex(Failure, "ordinary"):
            project.sync()
        css = self.app / "shared/style.css"
        css.unlink()
        css.symlink_to(backup / "index.html")
        with self.assertRaisesRegex(Failure, "ordinary"):
            pack(self.app)

    def test_invalid_metadata_and_asset_tags(self):
        for kwargs in (
            {"name": "../App"},
            {"bundle": "test.short"},
            {"template": "../../a"},
            {"bundle": "a.b.bad-id"},
        ):
            with self.assertRaises(Failure):
                generate(self.app, **kwargs)
        generate(self.app)
        (self.app / "shared/app.js").write_text('console.log("</sCrIpT>")')
        with self.assertRaises(Failure):
            pack(self.app)
        (self.app / "trio.json").write_text('{"version":1,"version":1}')
        with self.assertRaises(Failure):
            Project.load(self.app)

    def test_actual_archive_members_must_match_the_shared_revision(self):
        html = b"<main>test</main>"
        expected = digest(html)
        for platform, member in ARCHIVE_ENTRIES.items():
            if platform == "ios":
                package = self.root / "Test.app"
                package.mkdir()
                (package / member).write_bytes(html)
            else:
                package = self.root / platform
                with zipfile.ZipFile(package, "w") as z:
                    z.writestr(member, html)
            self.assertEqual(trio_runner.check_payload(platform, package, expected), expected)
            with self.assertRaisesRegex(Failure, "differ"):
                trio_runner.check_payload(platform, package, digest(b"changed"))
            if platform != "ios":
                with warnings.catch_warnings(), zipfile.ZipFile(package, "a") as z:
                    warnings.simplefilter("ignore", UserWarning)
                    z.writestr(member, html)
                with self.assertRaises(Failure):
                    trio_runner.check_payload(platform, package, expected)


class Journeys(TrioBase):
    def test_reject_empty_assertions_traversal_duplicates_and_arbitrary_commands(self):
        step = {"expect": ["Start"], "capture": "screen"}
        for steps in (
            [],
            [{}],
            [{"expect": []}],
            [{"tap": "Start"}],
            [{"expect": ["Start"]}],
            [{"expect": ["XX"], "capture": "../secret"}],
            [step, step],
            [{"shell": "ls"}, step],
            [{"expect": ["X", "X"]}, step],
            [{"relaunch": 1}, step],
            [{"tap": "X", "capture": "X"}, step],
        ):
            with self.subTest(steps=steps), self.assertRaises(Failure):
                trio_journey.parse_flow(json.dumps({"version": 1, "steps": steps}).encode())

    def test_semantic_wait_retries_observations_but_never_repeats_a_tap(self):
        tree = {"nodes": [{"label": "Start"}]}
        device = mock.Mock()
        device.call.side_effect = [
            Failure("UI_UNAVAILABLE", "loading", 3),
            {"nodes": []},
            tree,
            Failure("UI_NO_RECEIPT", "uncertain", 4),
        ]
        result = {}
        flow = {"steps": [{"expect": ["Start"]}, {"tap": "Start"}, {"expect": ["Ready"], "capture": "after"}]}
        with mock.patch("simharbor.trio_journey.time.sleep"), self.assertRaisesRegex(Failure, "uncertain"):
            trio_journey.run("ios", device, flow, self.root, result)
        self.assertEqual([call.args[0] for call in device.call.call_args_list], ["ui.tree"] * 3 + ["ui.tap"])
        self.assertEqual(result["step"], 2)
        self.assertEqual(result["assertions"], 1)
        self.assertFalse(result["captures"])

    def test_label_assertions_require_one_observation(self):
        device = mock.Mock()
        device.call.return_value = {"nodes": [{"label": "A"}]}
        with self.assertRaises(Failure) as error:
            trio_journey.expect("ios", device, ["A", "B"], timeout=0)
        self.assertEqual(error.exception.details["missing"], ["B"])

    def test_crop_uses_device_reported_geometry_without_image_alignment(self):
        ios = {
            "screen": [0, 0, 400, 880],
            "nodes": [{"id": "trio.web", "role": "WebView", "frame": [0, 60, 400, 800]}],
        }
        bounds = trio_journey.content_frame("ios", ios, 1200, 2640, [400, 740])
        self.assertEqual(bounds, (0, 270, 1200, 2220))
        for p in ("android", "harmony"):
            node = {"id": "web", "type": "android.webkit.WebView", "bounds": [0, 180, 1200, 2580]}
            self.assertEqual(trio_journey.content_frame(p, {"nodes": [node]}, 1200, 2640, [400, 740]), bounds)
            with self.assertRaises(Failure):
                trio_journey.content_frame(p, {"nodes": []}, 1200, 2640, [400, 740])
            with self.assertRaises(Failure):
                trio_journey.content_frame(p, {"nodes": [node]}, 1200, 450, [400, 740])

    def test_dup_platforms_missing_ownership_and_inconsistent_flags(self):
        generate(self.app)
        for selected in ("", "ios,", "ios,ios", "web", "all"):
            with self.assertRaises(Failure):
                trio.selection(selected)
        for flags in (
            ["--out", self.app / "report"],
            ["--strict", "--tolerance", 1],
            ["--max-mean", "nan"],
            ["--size", "0x0"],
            ["--replace-harmony"],
            ["--harmony-target", "@managed"],
        ):
            self.invoke("verify", self.app, "--platforms", "ios", *flags, code=2)

    def test_doctor_and_missing_platform_block_whole_report(self):
        generate(self.app)
        with mock.patch("simharbor.harmony.doctor", return_value={"ready": False}):
            self.assertFalse(self.invoke("doctor", "--platforms", "harmony", code=3)["data"]["ready"])

        def missing(p, project, args, root, folder, expected, flow, result):
            if p == "harmony":
                raise Failure("TOOL_MISSING", "<missing>", 3)
            result.update(phase="verified", captures={})
            for s in flow["steps"]:
                if "capture" in s:
                    file = folder / (s["capture"] + "." + p + ".png")
                    write_png(file, 4, 4, b"\0" * 48)
                    result["captures"][s["capture"]] = {"path": str(file)}

        with mock.patch("simharbor.trio_runner.process", side_effect=missing):
            r = self.invoke("verify", self.app, "--size", "8x8", code=3)["data"]
        self.assertEqual(r["phase"], "blocked")
        self.assertIsNone(r["consistent"])
        self.assertFalse(r["passed"])
        self.assertEqual(len(r["comparisons"]), 5)
        self.assertIn("&lt;missing&gt;", Path(r["preview"]).read_text())
        self.assertNotIn("<missing>", Path(r["preview"]).read_text())

    def test_no_false_pass_on_empty_evidence(self):
        generate(self.app)

        def incomplete(*args):
            args[-1].update(phase="verified", captures={})

        with mock.patch("simharbor.trio_runner.process", side_effect=incomplete):
            r = self.invoke("verify", self.app, code=3)["data"]
        self.assertEqual(r["error"]["code"], "INCOMPLETE_EVIDENCE")

    def test_android_cleanup_checks_identity_and_restores_home(self):
        generate(self.app)
        old = home()
        replacement = mock.Mock(state={"avd": "another"})
        device = mock.Mock(state={})

        def create(project, package):
            device.state["avd"] = "test"

        device.create.side_effect = create
        with (
            mock.patch("simharbor.android.Device", side_effect=[device, replacement]),
            mock.patch("simharbor.android.build", side_effect=Failure("BUILD_FAILED", "fail", 1)),
        ):
            result = self.invoke("build", self.app, "--platforms", "android", code=3)["data"]["platforms"][
                "android"
            ]
        self.assertEqual(home(), old)
        self.assertIn("unchanged temporary AVD", result["error"]["message"])
        replacement.down.assert_not_called()
        device.down.assert_not_called()

    def test_harmony_refuses_implicit_target_and_never_changes_original_home(self):
        generate(self.app)
        project = Project.load(self.app)
        old = home()
        hap = self.root / "entry-unsigned.hap"
        with zipfile.ZipFile(hap, "w") as z:
            z.writestr(ARCHIVE_ENTRIES["harmony"], pack(self.app))
        fake = {"module": "entry", "bundle": project.bundle, "sha256": digest(hap.read_bytes())}
        args = SimpleNamespace(harmony_hap=hap, harmony_target=None, trio_action="run")
        folder = self.root / "output"
        folder.mkdir()
        with (
            mock.patch("simharbor.harmony_tools.inspect_hap", return_value=(None, fake)),
            mock.patch("simharbor.harmony.Device") as device,
            self.assertRaises(Failure) as fault,
        ):
            trio_runner.ohos(project, args, folder, project.require_current(), None, {})
        self.assertEqual(fault.exception.code, "TARGET_REQUIRED")
        device.assert_not_called()
        self.assertEqual(home(), old)


class Screens(TrioBase):
    def test_compare_all_pairs_and_report_true_pixel_differences(self):
        left, right = self.root / "left.png", self.root / "right.png"
        write_png(left, 4, 6, b"\0" * 72)
        write_png(right, 4, 6, b"\xff" * 72)
        base = ["compare", "--ios", left, "--android", left, "--harmony", right, "--strict"]
        result = self.command(*base, code=1)["data"]
        self.assertFalse(result["consistent"])
        self.assertFalse(result["passed"])
        self.assertEqual([row["passed"] for row in result["comparisons"]], [True, False, False])
        self.assertEqual([row["changedFraction"] for row in result["comparisons"]], [0, 1, 1])
        self.assertEqual(json.loads(Path(result["report"]).read_text()), result)
        html = Path(result["preview"]).read_text()
        self.assertIn("HarmonyOS", html)
        self.assertNotIn(str(self.root), html)
        for row in result["comparisons"]:
            self.assertTrue(Path(row["heatmap"]).exists())
        self.invoke(*base, "--out", self.root, code=2)
        self.assertFalse((self.root / "report.json").exists())

    def test_strict_checks_dimensions_and_normalized_mode_reports_original_sizes(self):
        left, right = self.root / "left.png", self.root / "right.png"
        write_png(left, 4, 6, b"\x7f" * 72)
        write_png(right, 8, 12, b"\x7f" * 288)
        base = ["compare", "--ios", left, "--android", right]
        res = self.invoke(*base, "--strict", code=1)["data"]
        self.assertEqual(res["comparisons"][0]["reason"], "SIZE_MISMATCH")
        r = self.invoke(*base, "--size", "4x6")["data"]
        self.assertTrue(r["passed"])
        self.assertEqual(r["comparisons"][0]["actualSize"], [8, 12])
        self.assertEqual(r["comparisons"][0]["referenceSize"], [4, 6])

    def test_invalid_inputs(self):
        src = self.root / "bad.png"
        src.write_text("not png")
        self.assertEqual(
            self.invoke("compare", "--ios", src, "--android", src, code=2)["error"]["code"], "INVALID_PNG"
        )
        self.invoke("compare", "--ios", src, code=2)
        with self.assertRaises(Failure):
            trio_report.settings(
                SimpleNamespace(strict=False, size="5x5000", max_fraction=None, max_mean=None, tolerance=None)
            )
