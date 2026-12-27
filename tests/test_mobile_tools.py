"""Tool selection is local to the operator and independent of each source archive."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from simharbor import android_device, build, cloud_harmony, media_check, mobile_tools, sandbox
from simharbor.errors import Failure


class MobileToolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.kit = self.home / "Mobile Tools"
        env = patch.dict(
            os.environ,
            {"HOME": str(self.home), "PATH": str(self.home), "SIMHARBOR_MOBILE_TOOLS": str(self.kit)},
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)

    def executable(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 91\n")
        path.chmod(0o700)
        return str(path)

    def test_relocated_toolchain_drives_all_native_profiles_without_shelling_out(self):
        kit = self.kit
        gradle = self.executable(kit / "android/gradle-8.11.1/bin/gradle")
        jdk = kit / "android/jdk/Contents/Home"
        self.executable(jdk / "bin/java")
        self.executable(jdk / "bin/javac")
        (jdk / "release").write_text('JAVA_VERSION="17.0.1"')
        (kit / "android/offline-maven").mkdir()
        bazel = self.executable(kit / "bin/bazelisk")
        for name in ("ffmpeg", "ffprobe"):
            self.executable(kit / f"media/node_modules/@{name}-installer/darwin-arm64/{name}")
        (kit / "harmony/images/system-image").mkdir(parents=True)
        sdk = kit / "harmony/command-line-tools/sdk"
        (sdk / "default/openharmony/ets").mkdir(parents=True)
        with patch.object(subprocess, "Popen", side_effect=AssertionError("static checks only")):
            self.assertEqual(android_device.tools()["gradle"], Path(gradle))
            self.assertEqual(android_device.tools()["sdk"], kit / "android/sdk")
            self.assertEqual(mobile_tools.gradle_home(), str(kit / "android/gradle-home"))
            self.assertEqual(build.bazel_tool(), bazel)
            settings = cloud_harmony.settings()
            self.assertEqual(settings["tools"]["sdk"], str(sdk))
            self.assertEqual(settings["java"], str(jdk))
            self.assertEqual(settings["imageRoot"], str(kit / "harmony/images"))
            checks = sandbox.doctor()["checks"]
            self.assertTrue(checks["Bazel launcher"]["found"])
            Path(bazel).chmod(0o600)
            self.assertFalse(sandbox.doctor()["checks"]["Bazel launcher"]["found"])
            for key in ("Offline Maven directory", "FFmpeg and ffprobe", "Gradle", "HarmonyOS JDK 17+"):
                self.assertTrue(checks[key]["found"], key)
        self.assertFalse((kit / "android/gradle-home").exists())

    def test_explicit_host_overrides_and_current_default_are_preserved(self):
        with patch.dict(
            os.environ,
            JAVA_HOME=str(self.home),
            ANDROID_HOME=str(self.home),
            GRADLE_USER_HOME="cache",
            FFMPEG="alternative",
        ):
            self.assertEqual(android_device.tools()["jdk"], self.home)
            self.assertEqual(android_device.tools()["sdk"], self.home)
            self.assertEqual(media_check.tool("ffmpeg"), "alternative")
            self.assertEqual(mobile_tools.gradle_home(), "cache")
        del os.environ["SIMHARBOR_MOBILE_TOOLS"]
        self.assertEqual(mobile_tools.directory(), Path(__file__).resolve().parents[1] / ".tools")

    def test_second_coordinator_reuses_versioned_operator_harmony_kit(self):
        other = self.home / "other coordinator"
        depot = self.kit / "harmony-6.1.1"
        cli = depot / "command-line-tools"
        sdk = cli / "sdk/default/openharmony"
        (sdk / "ets").mkdir(parents=True)
        (depot / "profile").mkdir()
        (depot / "images/system-image").mkdir(parents=True)
        for tool in ("bin/hvigorw", "bin/ohpm", "emulator/Emulator"):
            self.executable(cli / tool)
        self.executable(sdk / "toolchains/hdc")
        with patch.dict(os.environ, SIMHARBOR_CLOUD_HOME=str(other)):
            cfg = cloud_harmony.settings()
            self.assertEqual(cfg["tools"]["sdk"], str(cli / "sdk"))
            self.assertEqual(cfg["tools"]["hdc"], str(sdk / "toolchains/hdc"))
            self.assertEqual(cfg["tools"]["emulator"], str(cli / "emulator/Emulator"))
            self.assertEqual(cfg["imageRoot"], str(depot / "images"))
            self.assertEqual(cfg["profile"], str(depot / "profile"))
            with patch.dict(os.environ, SIMHARBOR_HARMONY_PROFILE=str(self.home)):
                self.assertEqual(cloud_harmony.settings()["profile"], str(self.home))
            (depot / "profile").rmdir()
            (depot / "profile").symlink_to(self.home)
            self.assertIsNone(cloud_harmony.settings()["profile"])
            self.assertFalse(other.exists())

    @patch.object(sys, "platform", "linux")
    def test_bad_mobile_root_never_runs_relative_programs_or_blocks_inspection(self):
        self.executable(self.home / "docker")
        for bad in ("relative", "/", "/a/../b", "/tmp/line\nbreak"):
            with self.subTest(value=bad), patch.dict(os.environ, SIMHARBOR_MOBILE_TOOLS=bad):
                with self.assertRaises(Failure):
                    android_device.tools()
                report = sandbox.doctor()
                self.assertTrue(report["ok"])
                self.assertFalse(report["checks"]["Mobile tools directory"]["found"])

    def test_snapshot_writer_and_reader_share_a_destination_outside_the_checkout(self):
        cache = self.home / "cache"
        contents = cache / "caches/modules-2/files-2.1"
        items = ["com.android.tools.build/gradle/8.7.3", "androidx.media3/player/1.0"]
        for item in items:
            folder = contents / item / "digest"
            folder.mkdir(parents=True)
            (folder / "lib.jar").write_bytes(b"test")
        script = Path(__file__).resolve().parents[1] / "scripts/android-offline"
        command = [sys.executable, "-B", str(script)]
        with patch.dict(os.environ, GRADLE_USER_HOME=str(cache)):
            subprocess.run(command, cwd=self.home, check=True, capture_output=True)
            again = subprocess.run(command, cwd=self.home, capture_output=True)
        self.assertNotEqual(again.returncode, 0)
        self.assertIn(b"Already prepared", again.stderr)
        self.assertEqual(mobile_tools.maven(), self.kit / "android/offline-maven")
        self.assertEqual((mobile_tools.maven() / "androidx/media3/player/1.0/lib.jar").read_bytes(), b"test")
        self.assertFalse((self.home / ".tools").exists())
