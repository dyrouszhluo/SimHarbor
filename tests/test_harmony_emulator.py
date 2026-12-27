"""Exercise only temporary executables. Never touch an installed DevEco or a user's simulator."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

from simharbor import harmony, harmony_emulator
from simharbor.common import parse_json, write_json
from tests.base import Case

VERSION = "HarmonyOS 6.1.1(24)"
HARBOR = Path(__file__).resolve().parents[1] / "harbor"
# The fixture includes an unrelated instance and a connected USB target. Neither may be selected.
EMULATOR = r"""#!/bin/sh
set -eu
cd "$SIMHARBOR_HOME"
echo "$*" >> emulator-calls
case "$1" in
    -help)
        echo "-help -imageList -create -start -stop"
        if [ ! -f no-headless ]; then echo -noWindow; fi ;;
    -imageList)
        test "$*" = "-imageList -downloaded true" || test "$*" = "-imageList"
        cat images.json ;;
    -install)
        test "$#" = 7
        test "$2" = -deviceType
        test "$3" = phone
        test "$4" = -osVersion
        test "$6" = -imageRoot
        test -d "$7"
        if [ ! -f bad-install ]; then
            mkdir -p "$7/system-image/HarmonyOS-24/phone_all_arm64"
            echo test > "$7/system-image/HarmonyOS-24/phone_all_arm64/system.img"
        fi ;;
    -list)
        test "$2" = -details
        if [ -f private-only ]; then
            if [ "$#" = 2 ]; then echo '[Empty]'; exit; fi
            test "$3" = -instancePath
            test "$4" = "$(cat location)"
            if [ -f expected-images ]; then
                test "$5" = -imageRoot
                test "$6" = "$(cat expected-images)"
            fi
        fi
        printf '[{"name":"UsersPhone","uuid":"other","isRunning":true}'
        if [ -f created ]; then
            printf ',{"name":"%s","uuid":"%s","deviceType":"phone","instancePath":"%s",' \
              "$(cat created)" "$(cat uuid)" "$(cat location)"
            if [ -f running ] && [ -f private-only ]; then printf '"isRunning":"true","hw.hdc.port":"%s"}' "$(cat running)"
            elif [ -f running ]; then printf '"isRunning":true,"hdcPort":"%s"}' "$(cat running)"
            else printf '"isRunning":false}'; fi
        fi
        echo ']' ;;
    -create)
        test "$3" = -deviceType
        test "$4" = phone
        test "$5" = -osVersion
        test "$6" = 'HarmonyOS 6.1.1(24)'
        test "$7" = -instancePath
        test -d "$8"
        test ! -e created
        mkdir "$8/$2"
        echo "$8" > location
        echo owned-uuid > uuid
        echo "$2" > created ;;
    -start)
        test "$2" = "$(cat created)"
        test "$3" = -instancePath
        test "$4" = "$(cat location)"
        test "$5" = -hdcport
        echo "$6" > running ;;
    -stop)
        test "$2" = "$(cat created)"
        test "$3" = -instancePath
        test "$4" = "$(cat location)"
        rm running ;;
    *) exit 1 ;;
esac
"""
HDC = r"""#!/bin/sh
set -eu
cd "$SIMHARBOR_HOME"
echo "$*" >> hdc-calls
if [ "$*" = "list targets -v" ]; then
    echo "ExistingDevice USB Connected"
    if [ -f running ]; then echo "127.0.0.1:$(cat running) TCP Connected"; fi
else
    test "$1" = -t
    test "$2" = "127.0.0.1:$(cat running)"
    shift 2
    test "$*" = "shell aa force-stop io.demo.stage"
    echo "force stop process successfully."
fi
"""


class EmulatorTests(Case):
    def setUp(self):
        super().setUp()
        self.base = Path(os.environ["SIMHARBOR_HOME"])
        env = {}
        for key, script in (("HARMONY_EMULATOR", EMULATOR), ("HDC", HDC)):
            tool = self.base / key
            tool.write_text(script)
            tool.chmod(0o700)
            env[key] = str(tool)
        env["DEVECO_CLI"] = str(self.base / "absent")
        settings = patch.dict(os.environ, env)
        settings.start()
        self.addCleanup(settings.stop)
        write_json(
            self.base / "images.json",
            [
                {"osVersion": VERSION, "deviceType": "phone", "releaseType": "Release", "downloaded": "true"},
                {
                    "osVersion": "HarmonyOS 6.0.1(21)",
                    "deviceType": "phone",
                    "releaseType": "Release",
                    "downloaded": "false",
                },
            ],
        )
        self.parser = argparse.ArgumentParser()
        harmony.register(self.parser.add_subparsers())

    def action(self, *args):
        return harmony.handle(self.parser.parse_args(["harmony", "emulator", *args]))

    def create(self):
        return self.action("create", "--os-version", VERSION)

    def test_cli_help_and_missing_emulator_stay_off_user_targets(self):
        with patch.dict(os.environ, HARMONY_EMULATOR=str(self.root / "missing")):
            result = subprocess.run([HARBOR, "harmony", "emulator", "doctor"], capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 3)
        self.assertEqual(json.loads(result.stdout)["error"]["phase"], "blocked")
        self.assertFalse((self.base / "hdc-calls").exists())
        self.assertTrue(self.action("doctor")["headless"])
        self.assertEqual([i["osVersion"] for i in self.action("images")["images"]], [VERSION])
        self.assertFalse((self.base / "hdc-calls").exists())

    def test_no_external_target_or_automatic_license_or_image_download(self):
        for op in ("start", "status", "stop"):
            self.raises("EMULATOR_BLOCKED", self.action, op)
        self.raises("EMULATOR_BLOCKED", self.action, "create", "--os-version", "HarmonyOS 6.0.1(21)")
        self.raises("INVALID_ARGUMENT", self.action, "create", "--os-version=-install;id")
        self.assertNotIn("-create", (self.base / "emulator-calls").read_text())
        self.assertFalse((self.base / "hdc-calls").exists())

    def test_owned_lifecycle_cannot_mutate_another_target(self):
        result = self.create()
        self.assertRegex(result["name"], r"^Harbor[a-f0-9]{16}$")
        self.raises("EMULATOR_BLOCKED", self.create)
        self.assertEqual(self.action("status")["state"], "stopped")
        running = self.action("start")
        self.assertFalse(running["window"])
        self.assertEqual(self.action("status")["target"], running["target"])
        self.assertRegex(running["target"], r"^127\.0\.0\.1:1\d{4}$")
        self.assertTrue(harmony.Device("@managed", "io.demo.stage").stop()["stopped"])
        self.assertEqual(self.action("stop")["state"], "stopped")
        self.raises("TARGET_UNAVAILABLE", harmony.Device, "@managed", "io.demo.stage")
        calls = (self.base / "emulator-calls").read_text()
        self.assertIn(" -noWindow", calls)
        self.assertIn("-stop " + result["name"], calls)
        for arg in ("UsersPhone", "-force", "-install", "license", "-config", "-delete"):
            self.assertNotIn(arg, calls)
        self.assertNotIn("ExistingDevice", (self.base / "hdc-calls").read_text())

    def test_explicit_download_never_accepts_licenses_and_reuses_the_private_image(self):
        catalog = self.action("images", "--available")["images"]
        self.assertEqual([row["downloaded"] for row in catalog], [True, False])
        first = self.action("download", "--os-version", VERSION)
        other = self.action("download", "--os-version", VERSION)
        self.assertNotEqual(first["imageRoot"], other["imageRoot"])
        self.assertTrue(Path(first["imageRoot"]).is_relative_to(self.base))
        self.action("create", "--os-version", VERSION, "--image-root", first["imageRoot"])
        self.action("start")
        self.action("stop")
        calls = (self.base / "emulator-calls").read_text()
        commands = [line for line in calls.splitlines() if not line.startswith("-list ")]
        self.assertEqual(sum("-imageRoot " + first["imageRoot"] in line for line in commands), 3)
        for forbidden in ("-force", "license", "accept", "-config"):
            self.assertNotIn(forbidden, calls)

    def test_no_download_for_unknown_release_or_success_for_missing_image(self):
        self.raises("EMULATOR_BLOCKED", self.action, "download", "--os-version", "HarmonyOS 9.2.1(41)")
        self.assertNotIn("-install", (self.base / "emulator-calls").read_text())
        (self.base / "bad-install").touch()
        self.raises("EMULATOR_BLOCKED", self.action, "download", "--os-version", VERSION)
        self.raises(
            "EMULATOR_BLOCKED", self.action, "create", "--os-version", VERSION, "--image-root", str(self.root)
        )
        self.assertFalse((self.base / "created").exists())

    def test_private_listing_honors_image_root_and_hw_hdc_port(self):
        (self.base / "private-only").touch()
        image = self.action("download", "--os-version", VERSION)["imageRoot"]
        (self.base / "expected-images").write_text(image)
        self.action("create", "--os-version", VERSION, "--image-root", image)
        target = self.action("start")["target"]
        self.assertEqual(self.action("status")["target"], target)
        self.assertEqual(self.action("stop")["state"], "stopped")
        self.assertNotIn("tconn", (self.base / "hdc-calls").read_text())

    def test_unreported_port_requires_the_exact_launcher_owning_the_socket(self):
        self.create()
        target = self.action("start")["target"]
        instance = harmony_emulator.Managed(harmony_emulator.tools())
        record = instance.directory / ".launcher"
        write_json(record, {"pid": 1234, "window": False})
        missing = {"hw.hdc.port": "notset"}
        cmd = f"{os.getuid()} " + " ".join(map(str, instance._launch_args(False)))
        listener = f"p1234\nf8\nn{target}"
        with patch.object(Path, "is_file", return_value=True):
            for output in (
                [None],
                [cmd + " extra"],
                [cmd, ""],
                [cmd, listener + "0"],
                [cmd, "p1235\nf8\nn" + target],
            ):
                with patch.object(harmony_emulator, "run", side_effect=output):
                    self.raises("EMULATOR_BLOCKED", instance.serial, missing)
            with patch.object(harmony_emulator, "run", side_effect=[cmd, listener]):
                self.assertEqual(instance.serial(missing), target)
            with patch.object(harmony_emulator, "run") as command:
                self.raises("EMULATOR_BLOCKED", instance.serial, {**missing, "serial": "127.0.0.1:1"})
                command.assert_not_called()
        self.action("stop")

    def test_hdc_connection_is_only_attempted_at_start_for_an_owned_listener(self):
        self.create()
        target = self.action("start")["target"]
        instance = harmony_emulator.Managed(harmony_emulator.tools())
        item = instance.current()
        with (
            patch.object(instance, "current", return_value=item),
            patch.object(harmony_emulator, "targets", return_value=[]) as listing,
            patch.object(instance, "_owns_listener", return_value=False) as owns,
            patch.object(harmony_emulator, "run") as command,
        ):
            self.raises("EMULATOR_BLOCKED", instance.status, connect=True)
            owns.return_value = True
            self.raises("EMULATOR_BLOCKED", instance.status)
            command.assert_not_called()
            listing.side_effect = [[], [{"target": target, "state": "Connected", "transport": "TCP"}]]
            self.assertEqual(instance.status(connect=True)["target"], target)
            command.assert_called_once_with([instance.paths["hdc"], "tconn", target], timeout=10, check=False)
        self.action("stop")

    def test_headless_not_supported_never_auto_opens_window(self):
        self.create()
        (self.base / "no-headless").touch()
        self.raises("EMULATOR_BLOCKED", self.action, "start")
        self.assertFalse((self.base / "running").exists())
        self.assertTrue(self.action("start", "--window")["window"])
        self.assertNotIn("-noWindow", (self.base / "emulator-calls").read_text())
        self.action("stop")

    def test_tampered_uuid_port_or_marker_blocks_stop_and_controls(self):
        name = self.create()["name"]
        self.action("start")
        device = harmony.Device("@managed", "io.demo.stage")
        for file, value in (
            (self.base / "uuid", "reused"),
            (self.base / "running", "9999"),
            (self.base / "location", str(self.root)),
            (self.base / "harmony" / name / ".owner", "{}"),
        ):
            previous = file.read_text()
            file.write_text(value)
            self.raises("EMULATOR_BLOCKED", self.action, "stop")
            self.raises("EMULATOR_BLOCKED", device.stop)
            file.write_text(previous)
        self.assertNotIn("-stop", (self.base / "emulator-calls").read_text())
        self.assertNotIn("-t ", (self.base / "hdc-calls").read_text())
        self.action("stop")

    def test_only_authorized_hdc_id_on_real_stdio_transport(self):
        command = [
            HARBOR,
            "harmony",
            "mcp",
            "--target",
            "ExistingDevice",
            "--bundle",
            "io.demo.stage",
            "--read-only",
        ]
        msg = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "harmony_discover", "arguments": {}},
        }
        result = subprocess.run(command, input=json.dumps(msg) + "\n", capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        discovery = json.loads(result.stdout)["result"]["structuredContent"]
        self.assertTrue(discovery["readOnly"])
        self.assertNotIn("harmony_install", discovery["tools"])
        self.assertEqual((self.base / "hdc-calls").read_text().strip(), "list targets -v")
        command[command.index("ExistingDevice")] = "absent"
        failed = subprocess.run(command, capture_output=True, text=True, timeout=15)
        self.assertEqual(failed.returncode, 3)
        self.assertEqual(failed.stdout, "")
        self.assertIn("TARGET_UNAVAILABLE", failed.stderr)

    def test_serial_fallback_only_for_exact_name_and_local_port(self):
        self.create()
        state = self.base / "harmony/emulator.json"
        data = parse_json(state.read_text())
        write_json(state, {**data, "port": 12003})
        with patch.dict(os.environ, DEVECO_CLI=os.environ["HDC"]):
            instance = harmony_emulator.Managed(harmony_emulator.tools())
        for candidate in ("other Running 127.0.0.1:12003", instance.name + " Running 10.0.0.5:12003"):
            with patch.object(harmony_emulator, "run", return_value=candidate):
                self.raises("EMULATOR_BLOCKED", instance.serial, {})
        with patch.object(harmony_emulator, "run", return_value=instance.name + " Running 127.0.0.1:12003"):
            self.assertEqual(instance.serial({}), "127.0.0.1:12003")
