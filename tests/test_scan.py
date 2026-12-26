import json
import os
import shlex
from pathlib import Path
from unittest.mock import patch

from simharbor import cli, scan
from tests.base import Case

ROOT = Path(__file__).resolve().parents[1]


class ScanTests(Case):
    def setUp(self):
        super().setUp()
        self.project = self.root / "O'Neil $(touch bad); *"
        self.project.mkdir()

    def put(self, relative, data=""):
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
        return path

    def projects(self):
        with patch("subprocess.Popen", side_effect=AssertionError("must not execute")):
            result = scan.scan(self.project)
        self.assertFalse(result["truncated"], result)
        return result["projects"]

    def check_commands(self, projects):
        parser = cli.parser()
        for item in projects:
            self.assertFalse(item["missing"], item)
            self.assertTrue(item["commands"])
            for command in item["commands"]:
                self.assertEqual(shlex.split(command["shell"]), command["argv"])
                self.assertEqual(command["argv"][0], "./harbor")
                parser.parse_args(command["argv"][1:])

    def test_repository_examples(self):
        args = cli.parser().parse_args(["scan", str(ROOT / "examples")])
        data = scan.handle(args)
        recipes = {(item["root"], item["kind"]): item for item in data["projects"]}
        for key in [
            ("Beacon", "xcode"),
            ("Beacon", "bazel"),
            ("Storefront", "xcode"),
            ("Cutleaf/ios", "xcode"),
            ("Cutleaf/ios", "bazel"),
            ("Cutleaf/android", "gradle"),
        ]:
            self.check_commands([recipes[key]])
        self.assertEqual(recipes["Cutleaf/android", "gradle"]["package"], "dev.simharbor.cutleaf")
        self.assertEqual(recipes["Beacon", "bazel"]["profile"], "bazel")

    def test_xcode_quoted_alternatives_and_no_implicit_scheme(self):
        work = "Mobile app.xcworkspace"
        self.put(f"{work}/contents.xcworkspacedata")
        for name in ["It's $(touch bad)", "Dev"]:
            self.put(f"{work}/xcshareddata/xcschemes/{name}.xcscheme")
        self.put("App.xcodeproj/project.pbxproj")
        self.put("App.xcodeproj/project.xcworkspace/contents.xcworkspacedata")
        self.put("App.xcodeproj/xcuserdata/local/xcschemes/Private.xcscheme")
        a, b, c = self.projects()
        self.assertEqual(a["missing"], ["shared scheme"])
        self.assertEqual(a["commands"], [])
        self.assertEqual({b["scheme"], c["scheme"]}, {"It's $(touch bad)", "Dev"})
        self.check_commands([b, c])
        self.assertIn(str(self.project / work), b["commands"][0]["argv"])

    def test_invalid_manifest_never_recommends_a_broken_sibling(self):
        self.put("App.xcodeproj/project.pbxproj")
        xcode = {"kind": "xcode", "path": "App.xcodeproj", "scheme": "App", "flags": ["SECRET"]}
        for other in [
            None,
            {**xcode, "path": "../App.xcodeproj"},
            {**xcode, "flags": "SECRET"},
            {"kind": "bazel", "target": "//:App"},
        ]:
            self.put("simharbor.json", json.dumps({"version": 1, "profiles": {"ok": xcode, "bad": other}}))
            (item,) = self.projects()
            self.assertTrue(item["missing"])
            self.assertFalse(item["commands"])
            self.assertNotIn("SECRET", json.dumps(item))

    def test_bazel_scopes_and_missing_macro_target(self):
        self.put("MODULE.bazel")
        self.put("App/BUILD.bazel", 'ios_application(\n name = "Hello",\n)\n# ios_application(name="Ignore")')
        self.put("Other/WORKSPACE")
        self.put("Other/BUILD", 'mobile_app(name="Unknown")')
        known, other = self.projects()
        self.assertEqual(known["target"], "//App:Hello")
        self.assertFalse(other["commands"])
        self.check_commands([known])

    def test_gradle_two_apps_one_library(self):
        self.put("android/settings.gradle.kts", 'include(\n ":client", ":kit", ":admin"\n)')
        self.put(
            "android/client/build.gradle.kts",
            'plugins { id("com.android.application") }\nandroid { defaultConfig { applicationId = "org.example.client" } }',
        )
        self.put(
            "android/kit/build.gradle.kts",
            'plugins { id("com.android.library") }\nandroid { namespace = "org.example.kit" }',
        )
        self.put("android/admin/build.gradle", "// applicationId 'org.fake'\napplicationId 'org.example.admin'")
        items = self.projects()
        self.assertEqual(
            {p["module"]: p["package"] for p in items},
            {"client": "org.example.client", "admin": "org.example.admin"},
        )
        self.check_commands(items)

    def test_gradle_ambiguity(self):
        self.put("settings.gradle", "include ':app'")
        for source in [
            'applicationId "a.b" + suffix',
            "applicationId rootProject.packageName",
            "applicationId 'org.example'\napplicationIdSuffix '.debug'",
            "applicationId 'org.example'\nproductFlavors { }",
            "applicationId 'a.b'\napplicationId 'c.d'",
            "applicationId 'a.b\"",
        ]:
            self.put("app/build.gradle", source)
            (item,) = self.projects()
            self.assertIn("debug applicationId", item["missing"])
            self.assertIsNone(item["package"])
            self.assertFalse(item["commands"])
        self.put("app/build.gradle", "applicationId 'org.example'")
        self.put("settings.gradle", "include ':other:app'")
        (item,) = self.projects()
        self.assertIn("included top-level module", item["missing"])
        self.assertFalse(item["commands"])
        self.put("settings.gradle.kts", 'include(":app")')
        (item,) = self.projects()
        self.assertFalse(item["commands"])

    def test_gradle_static_arguments_and_quoted_examples(self):
        self.put("settings.gradle", 'include(module(":app"))')
        self.put("app/build.gradle.kts", 'applicationId = "org.example"')
        self.assertFalse(self.projects()[0]["commands"])
        self.put("settings.gradle", "include 'app'")
        self.check_commands(self.projects())
        self.put("app/build.gradle.kts", 'val docs = """\napplicationId = "fake.id"\n"""\n')
        self.assertEqual(self.projects(), [])
        escaped = '"' + '\\"' * 50000
        self.assertEqual(scan.strip_comments(escaped), escaped)

    def test_gradle_not_assumed_mobile_and_nested_module_not_selected(self):
        self.put("settings.gradle", "include ':tools', ':phone:app'")
        self.put("tools/build.gradle", "apply plugin: 'java'")
        self.assertEqual(self.projects(), [])
        self.put("phone/app/src/main/AndroidManifest.xml")
        self.put("phone/app/build.gradle", "applicationId 'dev.example.phone'")
        (item,) = self.projects()
        self.assertIn("top-level application module", item["missing"])
        self.assertFalse(item["commands"])

    def test_stage_and_trio(self):
        self.put("trio.json", '{"version":1,"name":"Demo","bundle":"dev.test.demo","template":"blank"}')
        self.put("harmony/build-profile.json5", "SECRET")
        self.put("harmony/hvigorfile.ts", "throw new Error('SECRET')")
        self.put("harmony/AppScope/app.json5", "{app:{bundleName:'dev.test.demo',},} // comment")
        self.put(
            "harmony/entry/src/main/module.json5",
            "{module:{ name:'entry',type:'entry',abilities:[{name:'EntryAbility'}]}}",
        )
        trio, stage = self.projects()
        self.assertEqual([c["argv"][2] for c in trio["commands"]], ["check", "build"])
        self.assertEqual((stage["bundle"], stage["module"]), ("dev.test.demo", "entry"))
        self.check_commands([trio, stage])
        self.put("harmony/AppScope/app.json5", "{app:{bundleName:computed}}")
        self.assertIn("bundleName", self.projects()[1]["missing"])

    def test_framework_hints_are_not_build_claims(self):
        self.put("flutter/pubspec.yaml", "dependencies:\n  flutter:\n    sdk: flutter\n")
        self.put("rn/package.json", '{"dependencies":{"react-native":"*"}}')
        self.put("expo/package.json", '{"dependencies":{"expo":"*","react-native":"*"}}')
        self.put("rn/ios/Runner.xcodeproj/project.pbxproj")
        data = scan.scan(self.project)
        self.assertEqual(len(data["projects"]), 1)
        frameworks = {f["name"]: f["missing"] for f in data["frameworks"]}
        self.assertEqual(
            frameworks, {"React Native": ["android"], "Expo": ["ios", "android"], "Flutter": ["ios", "android"]}
        )

    def test_only_metadata_read_and_no_target_writes(self):
        for name in (
            ".env",
            "local.properties",
            "key.jks",
            "sign.p12",
            "credentials.json",
            "Sources/code.swift",
            "build-profile.json5",
            "app/hvigorfile.ts",
            "nested/BUILD",
            "settings.py",
        ):
            self.put(name, "SECRET")
        for folder in [".git", "build", "bazel-out", "node_modules", "Pods", "Foo.app", "oh_modules"]:
            self.put(folder + "/package.json", "SECRET")
        self.put("App.xcodeproj/project.pbxproj", "SECRET")
        self.put("package.json", '{"scripts":{"postinstall":"SECRET"}}')
        before = {p: p.stat().st_mtime_ns for p in self.project.rglob("*")}
        with patch("os.open", wraps=os.open) as opened:
            result = self.projects()
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.project.rglob("*")})
        names = [call.args[0] for call in opened.call_args_list if not call.args[1] & os.O_DIRECTORY]
        self.assertEqual(names, ["package.json"])

    def test_no_symlink_fifo_or_hardlink_reads(self):
        outside = self.root / "other"
        outside.mkdir()
        source = outside / "package.json"
        source.write_text('{"dependencies":{"expo":"*"}}')
        (self.project / "linked").symlink_to(outside)
        (self.project / "package.json").symlink_to(source)
        (self.project / "cycle").symlink_to(self.project)
        os.mkfifo(self.project / "simharbor.json")
        self.raises("SCAN_ROOT", scan.scan, self.project / "linked")
        self.raises("INVALID_ARGUMENT", scan.scan, "//")
        result = scan.scan(self.project)
        self.assertEqual((result["bytesRead"], result["frameworks"], result["projects"]), (0, [], []))
        os.link(source, self.project / "trio-hardlink")
        os.link(source, self.project / "pubspec.yaml")
        self.assertTrue(scan.scan(self.project)["truncated"])

    def test_limits_and_bad_input(self):
        self.put("A/trio.json")
        self.put("B/trio.json")
        self.put("package.json", "{}")
        for key in ("MAX_FILE", "MAX_BYTES", "MAX_DEPTH", "MAX_DIRS", "MAX_ENTRIES", "MAX_PROJECTS"):
            with patch.object(scan, key, 0):
                data = scan.scan(self.project)
                self.assertTrue(data["truncated"], key)
                self.assertFalse(any(i["commands"] for i in data["projects"]), key)
        self.put("simharbor.json", '{"version":1,"version":1}')
        self.assertIn("Invalid JSON", str(scan.scan(self.project)["warnings"]))
