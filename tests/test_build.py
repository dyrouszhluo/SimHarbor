import json
import os
import plistlib
import stat
import zipfile
from pathlib import Path
from unittest.mock import patch

from simharbor import build, devices, runtime, workspace
from simharbor.common import mkdir
from simharbor.errors import Failure
from tests.base import Case


class WorkspaceTests(Case):
    def test_discovers_project_and_rejects_ambiguous_profile(self):
        isolated = mkdir(self.root / "src")
        app = mkdir(isolated / "My App.xcodeproj")
        self.assertEqual(workspace.configure(app)["scheme"], "My App")
        self.assertEqual(workspace.configure(isolated)["kind"], "xcode")
        mkdir(isolated / "Other.xcodeproj")
        self.raises("PROJECT_AMBIGUOUS", workspace.configure, isolated)
        self.assertEqual(workspace.configure(isolated / "Other.xcodeproj", scheme="Shared")["scheme"], "Shared")

    def test_cannot_copy_home_or_accept_bazel_flags_as_labels(self):
        self.raises("INVALID_ARGUMENT", workspace.configure, Path.home())
        self.raises("INVALID_ARGUMENT", workspace.configure, self.root)
        repo = mkdir(self.root / "workspace")
        (repo / "MODULE.bazel").touch()
        for target in ("//../app", "//:My App", "--remote_cache=x", "//"):
            self.raises("INVALID_ARGUMENT", workspace.configure, repo, target=target)
        self.assertEqual(workspace.configure(repo, target="//:App")["kind"], "bazel")

    @patch("simharbor.workspace.run")
    def test_copy_does_not_resync(self, run):
        workspace.prepare(self.state)
        run.assert_not_called()

    @patch("simharbor.workspace.run")
    def test_mirror_uses_safe_links_and_resyncs(self, run):
        self.state["config"]["mode"] = "mirror"
        workspace.prepare(self.state)
        workspace.prepare(self.state)
        self.assertEqual(run.call_count, 2)
        args = run.call_args.args[0]
        for flag in (
            "--delete",
            "--safe-links",
            "--checksum",
            "--exclude=.git",
            "--exclude=.env",
            "--exclude=*.p12",
        ):
            self.assertIn(flag, args)

    def test_fingerprints_content_only(self):
        first = workspace.fingerprint(self.work)
        file = self.work / "Sources/App.swift"
        os.utime(file, (20000, 20000))
        (self.work / ".env").write_text("secret")
        mkdir(self.work / "bazel-out").joinpath("temp").write_text("generated")
        self.assertEqual(first, workspace.fingerprint(self.work))
        file.write_text("edited")
        self.assertNotEqual(first, workspace.fingerprint(self.work))


class BuildTests(Case):
    def test_archive_rejects_escape_and_symlink(self):
        for idx, unsafe in enumerate(("../outside", "Payload/Foo.app/../Info.plist", "/absolute", "sym")):
            path = self.root / (str(idx) + ".ipa")
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("Payload/Foo.app/Info.plist", "fake")
                entry = zipfile.ZipInfo(unsafe)
                if unsafe == "sym":
                    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
                z.writestr(entry, "/outside")
            self.raises("INVALID_ARGUMENT", build.unpack, path, self.work)
        self.assertFalse((self.root / "outside").exists())

    def test_stage_one_ipa_only(self):
        archive = self.root / "product.ipa"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(
                "Payload/Hello.app/Info.plist",
                plistlib.dumps(
                    {
                        "CFBundleIdentifier": "org.demo.Hello",
                        "CFBundleExecutable": "Hello",
                        "DTPlatformName": "iphonesimulator",
                    }
                ),
            )
            executable = zipfile.ZipInfo("Payload/Hello.app/Hello")
            executable.external_attr = 0o755 << 16
            z.writestr(executable, b"fake")
            z.writestr("Payload/Hello.app/Frameworks/Child.app/Info.plist", b"child")
            z.writestr("IgnoreMe", b"unused")
        result = build.stage(archive, self.work)
        self.assertEqual(result["bundleId"], "org.demo.Hello")
        self.assertTrue((self.work / "Hello.app/Hello").stat().st_mode & 0o111)
        self.assertFalse((self.work / "IgnoreMe").exists())
        self.raises("BUNDLE_MISMATCH", build.product_info, self.work / "Hello.app", "org.other")

    @patch("simharbor.build.run", return_value="platform IOS")
    def test_device_binary_not_accepted(self, _run):
        folder = mkdir(self.work / "Wrong.app")
        (folder / "Info.plist").write_bytes(
            plistlib.dumps(
                {
                    "CFBundleIdentifier": "dev.test.app",
                    "CFBundleExecutable": "Target",
                    "DTPlatformName": "iphoneos",
                }
            )
        )
        (folder / "Target").touch()
        self.raises("DEVICE_BUILD", build.product_info, folder)

    def test_symbols_must_match_the_executable_uuid_and_architecture(self):
        app = mkdir(self.work / "App.app")
        expected = mkdir(self.root / "App.app.dSYM")
        other = mkdir(self.root / "Wrong.app.dSYM")
        for folder in (expected, other):
            (mkdir(folder / "Contents/Resources/DWARF") / "App").touch()
        identity = "UUID: 11223344-5566-7788-1122-334455667788 (arm64) /App"
        different = identity.replace("11223344", "aaaaaaaa")
        with patch("simharbor.build.run", side_effect=[identity, different, identity.replace("arm64", "x86_64")]):
            result = build.stage_symbols(app, "App", [expected, other])
            self.assertEqual(result, {"symbolStatus": "unmatched"})
        with patch(
            "simharbor.build.run", side_effect=[identity, identity.lower().replace("uuid:", "UUID:"), ""]
        ) as run:
            result = build.stage_symbols(app, "App", [other, expected])
            self.assertEqual(result["symbolStatus"], "matched")
            self.assertEqual(run.call_args.args[0], ["ditto", expected, app.with_suffix(".app.dSYM")])
        self.assertEqual(build.stage_symbols(app, "App", [])["symbolStatus"], "unavailable")

    def test_debugger_path_quoting_and_command_substitution_guard(self):
        valid = mkdir(self.root / 'An "App".app.dSYM')
        self.assertIn(r"An \"App\".app.dSYM", runtime.symbol_command(valid))
        for value in ("two\nlines", "file" + chr(96) + "name"):
            self.raises("INVALID_ARGUMENT", runtime.lldb_path, value)

    def test_bep_uses_default_output_and_separates_disk_hits(self):
        events = [
            {
                "id": {"namedSet": {"id": "dsym"}},
                "namedSetOfFiles": {
                    "files": [
                        {"uri": "file:///tmp/My%20App.app.dSYM/Contents/Info.plist"},
                        {"uri": "file:///tmp/My%20App.app.dSYM/Contents/Resources/DWARF/App"},
                        {"uri": "file:///tmp/Other.zip"},
                    ]
                },
            },
            {"id": {"namedSet": {"id": "z"}}, "namedSetOfFiles": {"files": [{"uri": "file:///tmp/NotApp.zip"}]}},
            {"id": {"namedSet": {"id": "x"}}, "namedSetOfFiles": {"fileSets": [{"id": "y"}]}},
            {
                "id": {"namedSet": {"id": "y"}},
                "namedSetOfFiles": {
                    "fileSets": [{"id": "x"}],
                    "files": [
                        {"uri": "file:///tmp/My%20App.ipa"},
                        {"uri": "file://remote/X.ipa"},
                        {"uri": "file:///tmp/Thing.swiftmodule"},
                    ],
                },
            },
            {
                "completed": {
                    "success": True,
                    "outputGroup": [
                        {"name": "default", "fileSets": [{"id": "x"}]},
                        {"name": "other", "fileSets": [{"id": "z"}]},
                        {"name": "dsyms", "fileSets": [{"id": "dsym"}]},
                    ],
                }
            },
            {
                "buildMetrics": {
                    "actionSummary": {
                        "runnerCount": [
                            {"name": "disk cache hit", "count": "4"},
                            {"name": "remote cache hit", "count": "8"},
                            {"name": "internal", "count": "17"},
                        ],
                        "actionCacheStatistics": {"hits": "30"},
                    }
                }
            },
        ]
        path = self.work / "events.jsonl"
        path.write_text("\n".join(map(json.dumps, events)))
        outputs, counts, symbols = build.bazel_events(path)
        self.assertEqual(symbols, {Path("/tmp/My App.app.dSYM")})
        self.assertEqual(outputs, {Path("/tmp/My App.ipa")})
        self.assertEqual((counts["diskHits"], counts["remoteHits"], counts["incrementalHits"]), (4, 8, 30))

    def test_build_failure_preserves_previous_install_and_retains_diagnostics(self):
        self.state["product"] = {"id": "stable"}
        self.state["installed"] = {"bundleId": "org.demo", "pid": 10}

        def broken(state, root, output, test):
            (output / "build.log").write_text("Sources/App.swift:11: error: missing symbol\n")
            raise Failure("COMMAND_FAILED", "failed")

        with patch("simharbor.build._xcode", side_effect=broken):
            error = self.raises("BUILD_FAILED", build.build, self.state)
        self.assertIn("missing symbol", error.details["diagnostics"][0])
        state = devices.load("alpha")
        self.assertEqual(state["lastBuild"]["status"], "failed")
        self.assertEqual(state["installed"]["pid"], 10)
        self.assertEqual(state["product"]["id"], "stable")

    def test_xcode_success_needs_an_explicit_test_receipt(self):
        for raw in (None, "", "invalid", "[]", "{}", '{"passedTests":1}', '{"passedTests":true}'):
            with self.subTest(output=raw), patch("simharbor.build.run", side_effect=["", raw]):
                error = self.raises(
                    "TEST_RESULTS_UNAVAILABLE", build._xcode, self.state, self.work, self.work, True
                )
                self.assertEqual(error.exit_code, 3)
                self.assertTrue(error.details["resultBundle"].endswith(".xcresult"))

    def test_xcode_distinguishes_skips_failures_and_passes(self):
        base = {"passedTests": 2, "failedTests": 0, "skippedTests": 1, "totalTestCount": 3}
        for changes in ({"failedTests": 1}, {"passedTests": 0}, {"totalTestCount": 1}):
            with patch("simharbor.build.run", side_effect=["", json.dumps({**base, **changes})]):
                error = self.raises("TESTS_INCOMPLETE", build._xcode, self.state, self.work, self.work, True)
                self.assertEqual(error.exit_code, 1)
        with patch("simharbor.build.run", side_effect=["", json.dumps(base)]):
            product, result = build._xcode(self.state, self.work, self.work, True)
            self.assertIsNone(product)
            self.assertEqual(result["tests"], base)

    def test_independent_bazel_outputs_use_the_same_disk(self):
        states = [self.state, self.sandbox("other")]
        bases = set()
        caches = set()
        for state in states:
            state["config"] = {"kind": "bazel", "target": "//:Example"}
            with (
                patch("simharbor.build.run") as build_run,
                patch("simharbor.build.bazel_tool", return_value="bazel"),
                patch("simharbor.build.bazel_events", return_value=({Path("App.ipa")}, {}, set())),
            ):
                build._bazel(state, self.work, self.work, False)
                argv = build_run.call_args.args[0]
                self.assertIn("--apple_generate_dsym", argv)
                self.assertIn("--output_groups=+dsyms", argv)
                bases.update(arg for arg in argv if arg.startswith("--output_base="))
                caches.update(arg for arg in argv if arg.startswith("--disk_cache="))
        self.assertEqual(len(bases), 2)
        self.assertEqual(len(caches), 1)
