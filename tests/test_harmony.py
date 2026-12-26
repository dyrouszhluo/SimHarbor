"""Offline HarmonyOS regressions. Executables are isolated fixtures, never a real SDK or device."""

import argparse
import base64
import hashlib
import json
import os
import zipfile
from pathlib import Path
from unittest.mock import patch

from simharbor import harmony, harmony_device
from simharbor.common import mkdir, parse_json, write_json
from tests.base import Case

BUNDLE = "io.demo.stage"
SERIAL = "127.0.0.1:5555"
ACTIVE = f"""
User ID #100
  current mission lists:{{
    Mission ID #1
      AbilityRecord ID #9
        bundle name [{BUNDLE}]
        main name [EntryAbility]
        state #FOREGROUND  start time [152523]
        app state #FOREGROUND
    Mission ID #2
      AbilityRecord ID #10
        bundle name [org.other.app]
        state #BACKGROUND
        app state #FOREGROUND
 }}
"""

# Executed through simharbor.common.run. Unknown commands, target-less HDC, or shell strings fail.
FIXTURE = r"""#!/bin/sh
set -eu
root="$SIMHARBOR_HOME"
tool="${0##*/}"
(printf "%s" "$tool"; printf '\t%s' "$@"; printf '\n') >> "$root/calls"
if [ "$tool" = ohpm ]; then
    test "$*" = install
elif [ "$tool" = hvigorw ]; then
    test "$1" = assembleHap
    test "$DEVECO_SDK_HOME" = "$root/sdk"
    if [ ! -f "$root/stale" ]; then
        out=entry/build/default/outputs/default
        mkdir -p "$out"
        cp "$root/fixture.hap" "$out/entry-default-unsigned.hap"
    fi
elif [ "$*" = "list targets -v" ]; then
    cat "$root/targets"
else
    test "$tool" = hdc
    test "$1" = -t
    test "$2" = 127.0.0.1:5555
    shift 2
    case "$*" in
        "shell bm dump -a")
            echo com.ohos.launcher
            if [ -f "$root/installed" ]; then echo io.demo.stage; fi ;;
        install\ *)
            if [ "$2" = -r ]; then shift; fi
            test -f "$2"
            touch "$root/installed"
            echo '[Info]App install path:app.hap msg:install bundle successfully.' ;;
        "shell aa start -b io.demo.stage -a EntryAbility") echo 'start ability successfully.' ;;
        "shell aa force-stop io.demo.stage") echo 'force stop process successfully.' ;;
        "shell aa dump -l") cat "$root/active" ;;
        "shell pidof io.demo.stage") echo 1234 ;;
        "shell hilog -x -P 1234 -z 1") echo 'app log' ;;
        "shell uitest screenCap -p /data/local/tmp/simharbor-"*.png) ;;
        "shell uitest dumpLayout -p /data/local/tmp/simharbor-"*.json) ;;
        "file recv /data/local/tmp/simharbor-"*.png\ *) cp "$root/png" "$4" ;;
        "file recv /data/local/tmp/simharbor-"*.json\ *) cp "$root/layout" "$4" ;;
        "shell rm -f /data/local/tmp/simharbor-"*) ;;
        "shell uitest uiInput click "*|"shell uitest uiInput inputText "*|"shell uitest uiInput swipe "*) ;;
        *) exit 1 ;;
    esac
fi
"""


class HarmonyTests(Case):
    def setUp(self):
        super().setUp()
        self.env = Path(os.environ["SIMHARBOR_HOME"])
        for name in ("hvigorw", "ohpm", "hdc"):
            executable = self.env / name
            executable.write_text(FIXTURE)
            executable.chmod(0o700)
        mkdir(self.env / "sdk/default/openharmony/ets")
        env = patch.dict(
            os.environ,
            {
                "SIMHARBOR_HARMONY_TOOLS": str(self.env),
                "DEVECO_SDK_HOME": str(self.env / "sdk"),
                "HVIGORW": str(self.env / "hvigorw"),
                "OHPM": str(self.env / "ohpm"),
                "HDC": str(self.env / "hdc"),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.project = self.root / "Stage"
        (self.env / "targets").write_text(f"{SERIAL} TCP Connected demo hdc\nother USB Connected")
        (self.env / "active").write_text(ACTIVE)
        self.device = harmony.Device(SERIAL, BUNDLE)

    def calls(self):
        log = self.env / "calls"
        return [line.split("\t") for line in log.read_text().splitlines()] if log.exists() else []

    def hap(self, bundle=BUNDLE):
        path = self.root / "app-signed.hap"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("module.json", json.dumps({"app": {"bundleName": bundle}, "module": {"name": "entry"}}))
        return path

    def test_scaffold_serializes_the_label_and_does_not_ship_web_content_or_permissions(self):
        name = '示例 "Demo"'
        harmony.scaffold(self.project, name, "io.demo.19_Task")
        self.assertFalse((self.project / harmony.WEB).exists())
        manifest = parse_json((self.project / "AppScope/app.json5").read_text())["app"]
        self.assertEqual(manifest["bundleName"], "io.demo.19_Task")
        label = parse_json((self.project / "AppScope/resources/base/element/string.json").read_text())
        self.assertEqual(label["string"][0]["value"], name)
        module = parse_json((self.project / "entry/src/main/module.json5").read_text())["module"]
        self.assertNotIn("requestPermissions", module)
        page = (self.project / "entry/src/main/ets/pages/Index.ets").read_text()
        self.assertIn("$rawfile('web/index.html')", page)
        self.assertIn(".blockNetwork(true)", page)
        self.raises("INVALID_ARGUMENT", harmony.scaffold, self.project, "Other", BUNDLE)

    def test_doctor_is_local_and_reports_missing_tools(self):
        self.assertTrue(harmony.doctor()["ready"])
        with patch.dict(os.environ, HDC=str(self.root / "missing"), DEVECO_SDK_HOME=str(self.root / "none")):
            report = harmony.doctor()
            self.assertFalse(report["ready"])
            self.assertEqual(set(report["missing"]), {"hdc", "sdk"})
        self.assertEqual(self.calls(), [])

    def test_build_with_explicit_dependency_install_and_no_stale_second_success(self):
        harmony.scaffold(self.project, "Demo", BUNDLE)
        self.hap().rename(self.env / "fixture.hap")
        report = harmony.build(self.project, install_deps=True)
        self.assertEqual(report["variant"], "unsigned")
        self.assertEqual(report["bundle"], BUNDLE)
        self.assertEqual(report["sha256"], hashlib.sha256(Path(report["hap"]).read_bytes()).hexdigest())
        self.assertEqual([row[0] for row in self.calls()], ["ohpm", "ohpm", "hvigorw"])
        (self.env / "stale").touch()
        self.raises("BUILD_OUTPUT", harmony.build, self.project)
        self.raises("UNSIGNED_HAP", self.device.install, Path(report["hap"]))
        self.assertNotIn("hdc", [row[0] for row in self.calls()])

    def test_no_commands_for_invalid_ids_or_unsafe_build_paths(self):
        for target in ("", "any", "-a", "*", "one two", "x;y"):
            self.raises("INVALID_ARGUMENT", harmony.Device, target, BUNDLE)
        for bundle in ("org.app", "net._foo.test", "dev.bad_.example", "foo;id.bar.demo", "org..app", "a.b.c"):
            self.raises("INVALID_ARGUMENT", harmony.Device, SERIAL, bundle)
        for key in ("module", "target", "product"):
            self.raises("INVALID_ARGUMENT", harmony.build, self.project, **{key: "../other"})
        self.raises("INVALID_ARGUMENT", self.device.launch, "EntryAbility;id")
        self.raises("INVALID_ARGUMENT", self.device.interact, "ui.type", {"target": "input", "text": "hi;ls"})
        self.assertFalse(self.calls())

    def test_target_must_be_unique_and_connected_before_every_command(self):
        for listing in (
            "[Empty]",
            "other USB Connected",
            f"{SERIAL} TCP Unauthorized",
            f"{SERIAL} TCP Connected\n{SERIAL} USB Connected",
        ):
            (self.env / "targets").write_text(listing)
            self.raises("TARGET_UNAVAILABLE", self.device.stop)
        (self.env / "targets").write_text("[Fail] cannot connect")
        self.raises("HDC_LIST", self.device.status)
        self.assertEqual(self.calls(), [["hdc", "list", "targets", "-v"]] * 5)

    def test_install_pins_manifest_and_requires_explicit_update(self):
        self.raises("BUNDLE_MISMATCH", self.device.install, self.hap("com.other.app"))
        broken = self.root / "bad.hap"
        broken.write_bytes(b"not a HAP")
        self.raises("INVALID_HAP", self.device.install, broken)
        self.assertFalse(self.calls())
        hap = self.hap()
        self.assertTrue(self.device.install(hap)["installed"])
        self.raises("ALREADY_INSTALLED", self.device.install, hap)
        self.assertTrue(self.device.install(hap, replace=True)["installed"])
        installs = [c for c in self.calls() if c[3] == "install"]
        self.assertEqual(len(installs), 2)
        self.assertNotIn("-r", installs[0])
        self.assertIn("-r", installs[1])
        self.assertNotEqual(installs[0][-1], str(hap))
        self.assertFalse(Path(installs[0][-1]).exists())

    def test_unsigned_opt_in_never_targets_usb_or_remote_devices(self):
        hap = self.hap().rename(self.root / "demo-unsigned.hap")
        for key in ("TEST-USB", "10.1.0.1:5555", "127.0.0.1:65536"):
            self.raises(
                "INVALID_ARGUMENT", harmony.Device(key, BUNDLE).install, hap, allow_unsigned_emulator=True
            )
        self.assertEqual(self.calls(), [])
        self.assertTrue(self.device.install(hap, allow_unsigned_emulator=True)["installed"])

    def test_swipe_requires_both_points_and_velocity_within_limits(self):
        with (
            patch.object(self.device, "_capture", return_value=b"image"),
            patch.object(harmony_device, "png_size", return_value=(800, 1280)),
        ):
            self.raises("INVALID_ARGUMENT", self.device.swipe, 1, 2, 800, 100)
            self.raises("INVALID_ARGUMENT", self.device.swipe, 1, 2, 30, 100, 199)
            self.assertEqual(self.calls(), [])
            self.assertTrue(self.device.swipe(40, 60, 200, 90, 800)["sent"])
        self.assertEqual(self.calls()[-1][6:], ["swipe", "40", "60", "200", "90", "800"])

    def test_explicit_device_lifecycle_and_pid_scoped_logs(self):
        self.assertTrue(self.device.launch()["launched"])
        self.assertEqual(self.device.logs(1), {"pid": 1234, "lines": ["app log"]})
        self.assertTrue(self.device.status()["foreground"])
        self.assertTrue(self.device.stop()["stopped"])
        calls = self.calls()
        for i in range(0, len(calls), 2):
            self.assertEqual(calls[i], ["hdc", "list", "targets", "-v"])
            self.assertEqual(calls[i + 1][:3], ["hdc", "-t", SERIAL])

    def test_foreign_window_ambiguous_foreground_and_shell_failures(self):
        for screen in (ACTIVE.replace(BUNDLE, "org.other.app"), ACTIVE.replace("#BACKGROUND", "#FOREGROUND"), ""):
            (self.env / "active").write_text(screen)
            self.raises("APP_NOT_FOREGROUND", self.device.screenshot)
        self.assertTrue(all("uitest" not in c for c in self.calls()))
        with patch.object(
            harmony_device, "run", side_effect=[f"{SERIAL} TCP Connected", "[Fail] Failed to execute"]
        ):
            self.raises("HDC_ERROR", self.device.stop)

    def test_pixel_bounds_and_screenshot_never_overwrite(self):
        (self.env / "png").write_bytes(
            base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/Zt0AAAAASUVORK5CYII="
            )
        )
        result = self.device.screenshot()
        self.assertEqual((result["width"], result["height"]), (1, 1))
        output = Path(result["path"])
        output.write_bytes(b"keep")
        self.raises("OUTPUT_EXISTS", self.device.screenshot, output)
        self.assertEqual(output.read_bytes(), b"keep")
        self.raises("INVALID_ARGUMENT", self.device.tap, 1, 0)
        self.assertTrue(self.device.tap(0, 0)["sent"])
        self.assertEqual(len([c for c in self.calls() if "click" in c]), 1)
        self.raises("INVALID_SCREEN", harmony_device.png_size, b"not PNG")

    def test_flow_filters_other_windows_and_requires_a_real_final_assertion(self):
        node = {
            "attributes": {
                "id": "title",
                "text": "Hello",
                "enabled": "true",
                "clickable": "true",
                "bounds": "[1,2][5,6]",
                "type": "TextInput",
            }
        }
        layout = {
            "attributes": {},
            "children": [
                {"attributes": {"bundleName": owner}, "children": [node]} for owner in (BUNDLE, "org.other.app")
            ],
        }
        write_json(self.env / "layout", layout)
        path = self.root / "flow.json"
        tap = {"op": "ui.tap", "args": {"target": "title"}}
        form = {"op": "ui.type", "args": {"target": "title", "text": "World"}}
        wait = {"op": "ui.wait", "args": {"label": "Hello", "timeoutMs": 100}}
        write_json(path, {"steps": [tap]})
        self.raises("INVALID_ARGUMENT", self.device.verify, path)
        write_json(path, {"steps": [tap, {"op": "ui.type", "args": {"target": "x", "text": "$(id)"}}, wait]})
        self.raises("INVALID_ARGUMENT", self.device.verify, path)
        self.assertFalse(self.calls())
        write_json(path, {"steps": [tap, form, wait]})
        report = self.device.verify(path)
        self.assertEqual(report["assertions"], 1)
        self.assertEqual(report["phase"], "verified")
        self.assertTrue(Path(report["report"]).is_file())
        commands = [row[6:] for row in self.calls() if "uiInput" in row]
        self.assertEqual(commands, [["click", "3", "4"], ["inputText", "3", "4", "World"]])
        with patch.object(self.device, "tree", return_value={"nodes": [{"label": "Goodbye"}]}):
            write_json(path, {"steps": [wait]})
            failed = self.raises("ASSERTION_FAILED", self.device.verify, path)
            self.assertEqual(failed.details["report"]["phase"], "failed")

    def test_missing_bundle_or_foreground_change_cannot_send_a_tap(self):
        self.raises(
            "UI_UNAVAILABLE", harmony_device.parse_layout, {"attributes": {"bounds": "[0,0][1,1]"}}, BUNDLE
        )
        own = {"id": "ok", "enabled": True, "clickable": True, "bounds": [0, 0, 4, 4]}
        with patch.object(self.device, "tree", return_value={"nodes": [own, own]}):
            self.raises("TARGET_NOT_UNIQUE", self.device.interact, "ui.tap", {"target": "ok"})
        with patch.object(self.device, "tree", return_value={"nodes": [own]}):
            (self.env / "active").write_text(ACTIVE.replace(BUNDLE, "com.someone.else"))
            self.raises("APP_NOT_FOREGROUND", self.device.interact, "ui.tap", {"target": "ok"})
        self.assertTrue(all("uiInput" not in row for row in self.calls()))

    def test_cli_parse_only_requires_explicit_target_and_bundle(self):
        parser = argparse.ArgumentParser()
        harmony.register(parser.add_subparsers())
        args = parser.parse_args(["harmony", "tap", "--target", SERIAL, "--bundle", BUNDLE, "--point", "0", "3"])
        self.assertEqual(args.point, [0, 3])
        self.assertFalse(self.calls())
