import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from simharbor import android
from simharbor.android_console import AndroidConsole
from simharbor.android_device import Device, free_ports
from simharbor.cli import parser
from simharbor.common import write_json
from simharbor.errors import Failure

PACKAGE = "dev.simharbor.cutleaf"
XML = """<hierarchy>
<node package="dev.simharbor.cutleaf" class="android.widget.Button" enabled="true" clickable="true"
    resource-id="dev.simharbor.cutleaf:id/save" text="Save" content-desc="Export" bounds="[4,6][60,80]"/>
<node package="com.android.systemui" resource-id="system:id/save" text="Save" bounds="[4,6][60,80]"/>
</hierarchy>UI hierarchy dumped to: /dev/tty"""


class CreationTests(unittest.TestCase):
    def test_compact_motion_emulator_binds_resolution_to_private_home(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("simharbor.android_device.doctor", return_value={"apkReady": True, "systemImage": "image"}),
            patch("simharbor.android_device.free_ports", return_value=(5680, 52000)),
            patch("simharbor.android_device.run") as run,
        ):
            device = Device(Path(tmp))

            def avd(*args, **kwargs):
                base = Path(device.env["ANDROID_AVD_HOME"]) / (device.state["avd"] + ".avd")
                base.mkdir()
                (base / "config.ini").write_text("hw.lcd.width = 1080\n")

            run.side_effect = avd
            device.create(tmp, PACKAGE, apk_digest="d" * 64, compact=True)
            config = next(device.base.rglob("config.ini")).read_text()
            self.assertIn("hw.lcd.width=412", config)
            self.assertIn("hw.lcd.height=892", config)
            self.assertIn("hw.lcd.density=160", config)
            self.assertTrue(Device(Path(tmp)).state["compact"])
            self.assertNotIn("1080", config)
            with self.assertRaises(Failure) as failed:
                device.create(tmp, PACKAGE, apk_digest="d" * 64)
            self.assertEqual(failed.exception.code, "ALREADY_EXISTS")

    def test_failed_avd_creation_cannot_resurrect_an_unregistered_device(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("simharbor.android_device.doctor", return_value={"apkReady": True, "systemImage": "image"}),
            patch("simharbor.android_device.free_ports", return_value=(5680, 52000)),
            patch("simharbor.android_device.run") as run,
        ):
            device = Device(Path(tmp))
            run.side_effect = [Failure("COMMAND_FAILED", "avdmanager error"), ""]
            for error in (Failure, FileNotFoundError):
                with self.assertRaises(error):
                    device.create(tmp, PACKAGE, apk_digest="d" * 64)
                self.assertFalse(device.state)
                self.assertEqual(device.down(remove=True), {"state": "absent"})
                self.assertFalse(device.file.exists())
                self.assertFalse(list(device.root.iterdir()))

    def test_name_collision_cannot_delete_a_preexisting_avd(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("simharbor.android_device.doctor", return_value={"apkReady": True}),
            patch("simharbor.android_device.free_ports", return_value=(5680, 52000)),
            patch("simharbor.android_device.secrets.token_hex", return_value="a" * 16),
        ):
            device = Device(Path(tmp))
            other = device.root / ("harbor_" + "a" * 16)
            other.mkdir()
            with self.assertRaises(FileExistsError):
                device.create(tmp, PACKAGE, apk_digest="d" * 64)
            self.assertEqual(device.down(remove=True), {"state": "absent"})
            self.assertTrue(other.exists())


class AndroidTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"SIMHARBOR_HOME": temp.name})
        env.start()
        self.addCleanup(env.stop)
        self.device = Device()
        self.device.state = {
            "port": 5680,
            "serverPort": 52000,
            "avd": "harbor_1234567890abcdef",
            "package": PACKAGE,
            "project": str(Path(temp.name).resolve()),
            "emulator": 55,
            "server": 56,
        }
        self.device.base.mkdir()
        (self.device.base / ".owner").write_text(self.device.state["avd"])
        write_json(self.device.file, self.device.state)

    def test_concurrent_boot_lease_covers_the_gap_before_tcp_listeners_exist(self):
        with socket.socket(type=socket.SOCK_DGRAM) as first, socket.socket(type=socket.SOCK_DGRAM) as second:
            port, _ = free_ports(first)
            other, _ = free_ports(second)
            self.assertNotEqual(port, other)
            self.assertEqual(first.getsockname(), ("127.0.0.1", port))
            self.assertEqual(second.getsockname(), ("127.0.0.1", other))
        with socket.socket(type=socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", port))

    def test_failed_cold_boot_releases_the_lease_and_stops_only_the_new_child(self):
        leases = []

        def reserve(*, lease):
            free_ports(lease)
            leases.append(lease)

        def fail(child):
            self.assertNotEqual(leases[0].fileno(), -1)
            raise Failure("BOOT_FAILED", "Unreachable console.", 3)

        with (
            patch.object(self.device, "running", return_value=False),
            patch.object(self.device, "server_running", return_value=False),
            patch.object(self.device, "start_server", side_effect=reserve),
            patch.object(self.device, "spawn") as spawn,
            patch.object(self.device, "wait_for_boot", side_effect=fail),
            patch.object(self.device, "adb") as adb,
        ):
            spawn.return_value.poll.return_value = None
            with self.assertRaises(Failure) as err:
                self.device.boot()
            self.assertEqual(err.exception.code, "BOOT_FAILED")
            spawn.return_value.terminate.assert_called_once_with()
            adb.assert_not_called()
            self.assertEqual(leases[0].fileno(), -1)

    def test_no_matching_identity_no_change_or_removal(self):
        with (
            patch("simharbor.android_device.process_matches", return_value=True),
            patch.object(self.device, "adb", return_value="MyPhone\nOK") as adb,
        ):
            with self.assertRaisesRegex(Failure, "identity"):
                self.device.down(remove=True)
            adb.assert_called_once_with("emu", "avd", "name", timeout=5, check=False)
        self.assertTrue(self.device.file.exists())
        self.assertTrue(self.device.base.exists())

    def test_transient_shutdown_identity_requires_confirmed_exit_and_no_second_command(self):
        unknown = Failure("UNOWNED_DEVICE", "PID changed", 3)
        with (
            patch("simharbor.android_device.time.sleep"),
            patch.object(self.device, "running", side_effect=[True, unknown, unknown, unknown, False, False]),
            patch.object(self.device, "server_running", side_effect=[True, True, False]),
            patch.object(self.device, "command") as stop,
            patch.object(self.device, "adb") as stop_server,
        ):
            self.assertEqual(self.device.down(remove=True)["state"], "absent")
        stop.assert_called_once_with("emu", "kill", check=False)
        stop_server.assert_called_once_with("kill-server", check=False)

    def test_unresolved_identity_after_stop_retains_device_and_does_not_retry_stop(self):
        unknown = Failure("UNOWNED_DEVICE", "PID changed", 3)
        for second in (True, unknown):
            with (
                patch("simharbor.android_device.time.sleep"),
                patch.object(self.device, "running", side_effect=[True, unknown] + [second] * 59),
                patch.object(self.device, "server_running", return_value=True),
                patch.object(self.device, "command") as stop,
                patch.object(self.device, "adb") as stop_server,
                self.assertRaisesRegex(Failure, "PID changed"),
            ):
                self.device.down(remove=True)
            stop.assert_called_once_with("emu", "kill", check=False)
            stop_server.assert_not_called()
            self.assertTrue(self.device.file.exists())
            self.assertTrue(self.device.base.exists())

    def test_every_command_identifies_transport_and_name(self):
        with (
            patch("simharbor.android_device.process_matches", return_value=True),
            patch(
                "simharbor.android_device.run", side_effect=["harbor_1234567890abcdef\r\nOK", "done"]
            ) as invoke,
        ):
            self.assertEqual(self.device.command("shell", "wm", "size"), "done")
        base = [self.device.paths["adb"], "-P", 52000, "-s", "emulator-5680"]
        self.assertEqual(
            [c.args[0] for c in invoke.call_args_list],
            [base + ["emu", "avd", "name"], base + ["shell", "wm", "size"]],
        )

    def test_foreign_device_record_rejected(self):
        for key, value in (
            ("avd", "../../foreign"),
            ("package", "a.b; date"),
            ("port", 5554),
            ("serverPort", 5037),
        ):
            write_json(self.device.file, {**self.device.state, key: value})
            with self.assertRaisesRegex(Failure, "Invalid Android"):
                Device()

    def test_refuse_unowned_directory(self):
        (self.device.base / ".owner").unlink()
        with self.assertRaisesRegex(Failure, "directory"):
            Device()

    def test_remove_only_owned_data_and_repeat(self):
        other = self.device.root / "other"
        other.mkdir()
        with patch("simharbor.android_device.process_matches", return_value=False):
            self.assertEqual(Device().down(remove=True), {"state": "absent"})
            self.assertEqual(Device().down(remove=True), {"state": "absent"})
        self.assertTrue(other.exists())
        self.assertFalse(self.device.base.exists())

    def test_refuse_foreign_focus(self):
        self.device.command = Mock(return_value="mCurrentFocus=Window{abc u0 dev.simharbor.cutleafx/.Activity}")
        with self.assertRaisesRegex(Failure, "foreground"):
            android.artifact(self.device)
        self.device.command.assert_called_once_with("shell", "dumpsys", "window", "displays")

    def test_tap_unique_only_with_foreground_recheck(self):
        focused = "mCurrentFocus=Window{abc u0 dev.simharbor.cutleaf/.Activity}"
        self.device.command = Mock(side_effect=[focused, XML, focused, ""])
        node = android.interact(self.device, "ui.tap", {"label": "Save"})["element"]
        self.assertEqual(node["id"], "save")
        self.assertEqual(self.device.command.call_args, call("shell", "input", "tap", 32, 43))
        self.device.command = Mock(side_effect=[focused, XML.replace("com.android.systemui", PACKAGE)])
        with self.assertRaisesRegex(Failure, "exactly one"):
            android.interact(self.device, "ui.tap", {"label": "Save"})
        self.assertEqual(len(self.device.command.call_args_list), 2)

    def test_input_safety_before_tap(self):
        self.device.command = Mock()
        for text in ("a;date", "$(echo x)", "foo%stest", "a\nb", "'x'"):
            with self.assertRaises(Failure):
                android.interact(self.device, "ui.type", {"target": "save", "text": text})
        self.device.command.assert_not_called()

    def test_mp4_extraction_safety(self):
        self.device.command = Mock(return_value="symbolic link:871:73:89")
        for filename in ("../output.mp4", "x;id.mp4", "/media.mp4", "video.mp4.gz"):
            with self.assertRaises(Failure):
                android.artifact(self.device, filename=filename)
        self.device.command.assert_not_called()
        with self.assertRaisesRegex(Failure, "MP4"):
            android.artifact(self.device, filename="Cutleaf.mp4")
        self.device.command.assert_called_once_with(
            "shell", "run-as", PACKAGE, "stat", "-c", "%F:%s:%i:%Y", "files/Cutleaf.mp4", check=False
        )

    def test_no_overwriting_evidence(self):
        data = b"1234ftypxmoovymdat"
        stat = f"regular file:{len(data)}:73:89"
        self.device.command = Mock(side_effect=[stat, data, stat])
        path = self.device.root / "test.mp4"
        path.write_bytes(b"previous evidence")
        with self.assertRaisesRegex(Failure, "new output"):
            android.artifact(self.device, path, "Cutleaf.mp4")
        self.assertEqual(path.read_bytes(), b"previous evidence")

    def test_unavailable_tree_cannot_prove_absence(self):
        with self.assertRaises(Failure):
            android.parse_tree(XML, "org.other")
        with self.assertRaises(Failure):
            android.parse_tree(XML[:-60], PACKAGE)

    def test_reject_unsupported_operation_before_starting(self):
        path = self.device.root / "steps.json"
        self.device.command = Mock()
        for steps in (
            [{"op": "ui.tap", "args": {"target": "save"}}],
            [{"op": "app.launch"}, {"op": "runtime.wait", "args": {"where": {"x": True}}}],
            [
                {"op": "app.launch"},
                {"op": "ui.type", "args": {"target": "x", "text": ";"}},
                {"op": "ui.check", "args": {"target": "x"}},
            ],
        ):
            write_json(path, {"steps": steps})
            with self.assertRaises(Failure):
                android.verify(self.device, path)
        self.device.command.assert_not_called()

    def test_assertion_and_evidence(self):
        path = self.device.root / "steps.json"
        args = {"target": "save", "label": "Save", "value": "Export", "timeoutMs": 100}
        focused = "mCurrentFocus=Window{abc u0 dev.simharbor.cutleaf/.Activity}"
        self.device.command = Mock(side_effect=[focused, XML, focused, b"\x89PNG\r\n\x1a\n"])
        write_json(path, {"steps": [{"op": "ui.wait", "args": args}]})
        report = android.verify(self.device, path)
        self.assertEqual("verified", report["phase"])
        self.assertEqual(1, report["assertions"])
        self.assertEqual(report, json.loads(Path(report["report"]).read_text()))

    def test_parser(self):
        args = parser().parse_args(["android", "up", "--project", ".", "--package", PACKAGE, "--run"])
        self.assertEqual(args.android_action, "up")
        self.assertTrue(args.run)

    def test_console_pins_registered_device(self):
        console = AndroidConsole(self.device.root.parent)
        write_json(self.device.file, {**self.device.state, "package": "dev.some.other"})
        with self.assertRaisesRegex(Failure, "instance changed"):
            console.status()
        self.device.file.unlink()
        with self.assertRaisesRegex(Failure, "android up"):
            AndroidConsole(self.device.root.parent)

    def test_console_rejects_untrusted_actions(self):
        console = AndroidConsole(self.device.root.parent)
        with patch.object(Device, "command") as execute:
            for op, params in (
                ("pull", {"path": "/etc/passwd"}),
                ("verify", {"file": "other.json"}),
                ("logs", {"lines": True}),
                ("tap", {"x": 0, "y": "1;date"}),
                ("tap", {"x": 1, "y": False}),
                ("shell", {}),
                ("run", {"package": "com.example"}),
                ("test", {"args": ["--init-script"]}),
                ("back", {"device": "phone"}),
            ):
                with self.assertRaises(Failure):
                    console.action(op, params)
            execute.assert_not_called()

    def test_console_tap_bounds(self):
        console = AndroidConsole(self.device.root.parent)
        with (
            patch("simharbor.android.dimensions", return_value=(1080, 2340)),
            patch.object(Device, "command") as execute,
        ):
            for x, y in ((-1, 0), (0, 2340), (1080, 0), (0, -1)):
                with self.assertRaises(Failure):
                    console.action("tap", {"x": x, "y": y})
            execute.assert_not_called()
            execute.return_value = "mCurrentFocus=Window{abc u0 dev.simharbor.cutleaf/.Activity}"
            self.assertTrue(console.action("tap", {"x": 240, "y": 360})["sent"])
            self.assertEqual(execute.call_args, call("shell", "input", "tap", 240, 360))

    def test_console_verify_refuses_symlink(self):
        project = Path(self.device.state["project"])
        console = AndroidConsole(project)
        (project / "flow.json").symlink_to(self.device.file)
        with self.assertRaises(Failure):
            console.action("verify", {})

    def test_launch_rejects_foreign_activity(self):
        self.device.command = Mock(return_value="com.example/.EditorActivity")
        with self.assertRaisesRegex(Failure, "launcher"):
            android.launch(self.device)
        self.assertEqual(self.device.command.call_count, 1)

    @patch("simharbor.android.time.sleep")
    def test_cold_launch_waits_for_focus_without_resending_the_intent(self, sleep):
        self.device.command = Mock(
            side_effect=[
                PACKAGE + "/.EditorActivity",
                "Status: ok",
                "mCurrentFocus=Window{abc u0 com.android.launcher3/.Launcher}",
                "mCurrentFocus=Window{abc u0 " + PACKAGE + "/.EditorActivity}",
            ]
        )
        self.assertTrue(android.launch(self.device)["launched"])
        self.assertEqual(self.device.command.call_count, 4)
        self.assertEqual(
            self.device.command.call_args_list[2:],
            [call("shell", "dumpsys", "window", "displays")] * 2,
        )
        sleep.assert_called_once()

    def test_cold_launch_requires_own_package_even_for_an_authorized_picker(self):
        with (
            patch.object(android, "foreground", return_value=android.PICKER),
            patch("simharbor.android.time.monotonic", side_effect=[0, 16]),
            self.assertRaisesRegex(Failure, "foreground"),
        ):
            android._wait_for_launch(self.device, PACKAGE)

    def test_cold_launch_does_not_retry_transport_or_ownership_errors(self):
        problem = Failure("DEVICE_MISMATCH", "wrong device", 3)
        with patch.object(android, "foreground", side_effect=problem) as read, self.assertRaises(Failure) as err:
            android._wait_for_launch(self.device, PACKAGE)
        self.assertIs(err.exception, problem)
        read.assert_called_once()

    def test_type_into_editable_field(self):
        focused = "mCurrentFocus=Window{abc u0 dev.simharbor.cutleaf/.Activity}"
        self.device.command = Mock(
            side_effect=[focused, XML.replace("Button", "EditText"), focused, "", focused, ""]
        )
        android.interact(self.device, "ui.type", {"target": "save", "text": "First cut"})
        self.assertEqual(self.device.command.call_args, call("shell", "input", "text", "First%scut"))

    def test_console_pull_needs_explicit_filename(self):
        home = self.device.root.parent
        with self.assertRaises(Failure):
            AndroidConsole(home, movie="../foreign.mp4")
        with patch("simharbor.android.artifact") as extract:
            with self.assertRaises(Failure):
                AndroidConsole(home).action("pull", {})
            extract.assert_not_called()
            AndroidConsole(home, movie="demo.mp4").action("pull", {})
            self.assertEqual(extract.call_args.kwargs["filename"], "demo.mp4")

    def test_documents_picker_needs_bound_caller_and_video_intent(self):
        window = "mCurrentFocus=Window{ab u0 com.android.documentsui/com.android.documentsui.picker.PickActivity}"
        stack = """    * Hist  #1: ActivityRecord{90 u0 com.android.documentsui/.picker.PickActivity t10}
      launchedFromUid=10148 launchedFromPackage=dev.simharbor.cutleaf launchedFromFeature=null userId=0
      Intent { act=android.intent.action.OPEN_DOCUMENT cat=[android.intent.category.OPENABLE] typ=video/* flg=0x41 }
    * Hist  #0: ActivityRecord{ab u0 dev.simharbor.cutleaf/.EditorActivity t10}"""
        self.device.command = Mock(side_effect=[window, stack])
        self.assertEqual(android.foreground(self.device), "com.android.documentsui")
        for wrong in (
            stack.replace("video/*", "image/*"),
            stack.replace(PACKAGE, "com.example"),
            stack.replace("OPEN_DOCUMENT", "CREATE_DOCUMENT"),
        ):
            self.device.command = Mock(side_effect=[window, wrong])
            with self.assertRaises(Failure):
                android.foreground(self.device)

    def test_empty_video_picker_reports_a_hint_without_performing_an_input(self):
        picker = android.PICKER
        xml = f"""<hierarchy>
        <node package="{picker}" bounds="[0,0][180,40]" resource-id="{picker}:id/header_title" text="Recent files"/>
        <node package="{picker}" bounds="[0,50][180,90]" resource-id="{picker}:id/message" text="No items"/>
        </hierarchy>"""
        self.device.command = Mock(return_value=xml)
        with patch.object(android, "foreground", return_value=picker):
            self.assertEqual(android.tree(self.device)["diagnosis"]["code"], "PICKER_EMPTY")
            with self.assertRaises(Failure) as raised:
                android.interact(
                    self.device,
                    "ui.wait",
                    {"target": "android:id/title", "label": "Harbor-012345abcdef.mp4", "timeoutMs": 0},
                )
        self.assertEqual(raised.exception.code, "ASSERTION_FAILED")
        self.assertEqual(raised.exception.details["diagnosis"]["code"], "PICKER_EMPTY")
        self.assertEqual(
            self.device.command.call_args_list,
            [call("exec-out", "uiautomator", "dump", "/dev/tty", timeout=20)] * 2,
        )

    @patch("simharbor.android.time.sleep")
    @patch("simharbor.android.foreground", return_value=PACKAGE)
    def test_webview_warmup_reads_twice_but_only_taps_once(self, foreground, sleep):
        empty = f'<hierarchy><node package="{PACKAGE}" class="android.webkit.WebView" bounds="[0,0][100,200]"/></hierarchy>'
        self.device.command = Mock(side_effect=[empty, XML, ""])
        android.interact(self.device, "ui.tap", {"target": "save"})
        self.assertEqual(
            self.device.command.call_args_list,
            [
                call("exec-out", "uiautomator", "dump", "/dev/tty", timeout=20),
                call("exec-out", "uiautomator", "dump", "/dev/tty", timeout=20),
                call("shell", "input", "tap", 32, 43),
            ],
        )
        self.device.command = Mock(return_value=empty)
        with self.assertRaises(Failure) as raised:
            android.interact(self.device, "ui.wait", {"target": "save", "gone": True, "timeoutMs": 0})
        self.assertEqual(raised.exception.details["diagnosis"]["code"], "WEBVIEW_EMPTY")
        self.assertEqual(self.device.command.call_count, 2)

    def test_console_swipe_limits(self):
        console = AndroidConsole(self.device.root.parent)
        args = {"x1": 80, "y1": 150, "x2": 10, "y2": 200}
        with (
            patch("simharbor.android.dimensions", return_value=(100, 300)),
            patch.object(Device, "command") as execute,
        ):
            for changes in ({"duration": 100000}, {"duration": True}, {"x2": "10"}, {"x1": 120}, {"adb": "x"}):
                with self.assertRaises(Failure):
                    console.action("swipe", {**args, **changes})
            execute.assert_not_called()
            execute.return_value = "mCurrentFocus=Window{abc u0 dev.simharbor.cutleaf/.Activity}"
            console.action("swipe", args)
            self.assertEqual(execute.call_args, call("shell", "input", "swipe", 80, 150, 10, 200, 500))

    def test_only_local_media_command_may_import(self):
        with self.assertRaises(Failure):
            AndroidConsole(self.device.root.parent).action("media", {"file": "video.mp4"})
        self.device.command = Mock()
        video = self.device.root / "bad.mp4"
        video.write_bytes(b"not an mp4")
        with self.assertRaises(Failure):
            android.media(self.device, video)
        self.device.command.assert_not_called()

    @patch("simharbor.android.time.sleep")
    def test_retry_only_when_focus_during_transition_is_null(self, sleep):
        stub = Mock(
            side_effect=["mCurrentFocus=null", "mCurrentFocus=Window{abcd u0 dev.simharbor.cutleaf/.Activity}"]
        )
        self.device.command = stub
        self.assertEqual(android.foreground(self.device), PACKAGE)
        self.assertEqual(stub.call_args_list, 2 * [call("shell", "dumpsys", "window", "displays")])
        sleep.assert_called_once()

    def test_changed_export_never_saved(self):
        self.device.command = Mock(side_effect=["regular file:10:12:34", b"0123456789", "regular file:10:99:34"])
        path = self.device.root / "video.mp4"
        with self.assertRaisesRegex(Failure, "Wait for export"):
            android.artifact(self.device, path, "Cutleaf.mp4")
        self.assertFalse(path.exists())

    @patch("simharbor.android.run")
    def test_gradle_success_requires_tests_to_have_run(self, gradle):
        with self.assertRaisesRegex(Failure, "No executed"):
            android.build(self.device, test=True)
        result = Path(self.device.state["project"]) / "app/build/test-results/testDebugUnitTest"
        result.mkdir(parents=True)
        (result / "TEST-project.xml").write_text('<testsuite tests="8" skipped="0" failures="0" errors="0"/>')
        self.assertEqual(android.build(self.device, test=True)["summary"]["tests"], 8)
        self.assertEqual(gradle.call_count, 2)

    def test_reject_observe_before_any_action(self):
        path = self.device.root / "steps.json"
        self.device.command = Mock()
        write_json(
            path,
            {
                "steps": [
                    {"op": "app.launch"},
                    {"op": "ui.tap", "args": {"target": "save", "observe": {"targets": ["save"]}}},
                    {"op": "ui.check", "args": {"target": "save"}},
                ]
            },
        )
        with self.assertRaisesRegex(Failure, "observe"):
            android.verify(self.device, path)
        self.device.command.assert_not_called()

    @patch("simharbor.android.time.sleep")
    @patch("simharbor.android.tree")
    def test_wait_retries_busy_dump_but_cannot_infer_absence_or_repeat_input(self, tree, sleep):
        busy = Failure("UI_UNAVAILABLE", "busy")
        wrong_app = Failure("APP_NOT_FOREGROUND", "wrong app")
        tree.side_effect = [busy, android.parse_tree(XML, PACKAGE), wrong_app, busy]
        self.assertTrue(android.interact(self.device, "ui.wait", {"target": "save"})["matched"])
        with self.assertRaisesRegex(Failure, "wrong app"):
            android.interact(self.device, "ui.wait", {"target": "save", "gone": True})
        with self.assertRaisesRegex(Failure, "busy"):
            android.interact(self.device, "ui.tap", {"target": "save"})
        sleep.assert_called_once()

    def test_normal_stop_clears_confirmed_dead_pids(self):
        with (
            patch.object(self.device, "running", side_effect=[True, False, False, False, False]),
            patch.object(self.device, "server_running", side_effect=[True, True, False, False]),
            patch.object(self.device, "command") as command,
            patch.object(self.device, "adb") as adb,
            patch("simharbor.android_device.time.sleep"),
        ):
            result = self.device.down()
        command.assert_called_once_with("emu", "kill", check=False)
        adb.assert_called_once_with("kill-server", check=False)
        self.assertEqual(result["state"], "stopped")
        self.assertNotIn("server", Device().state)
        self.assertNotIn("emulator", Device().state)
        self.assertTrue(self.device.base.exists())

    def test_lost_shutdown_reply_still_requires_process_exit(self):
        with (
            patch.object(self.device, "running", return_value=True),
            patch.object(self.device, "server_running", return_value=True),
            patch.object(self.device, "command", return_value=None) as command,
            patch.object(self.device, "adb") as adb,
            patch("simharbor.android_device.time.sleep"),
        ):
            with self.assertRaises(Failure) as error:
                self.device.down(remove=True)
            self.assertEqual(error.exception.code, "STOP_FAILED")
            command.assert_called_once_with("emu", "kill", check=False)
            adb.assert_not_called()
            self.assertTrue(self.device.file.exists())
            self.assertTrue(self.device.base.exists())

    def test_unknown_process_cannot_erase_or_signal(self):
        with (
            patch("simharbor.android_device.run", return_value=None),
            patch("simharbor.android_device.os.kill", return_value=None) as probe,
            patch.object(self.device, "adb") as adb,
        ):
            with self.assertRaises(Failure) as error:
                self.device.down(remove=True)
            self.assertEqual(error.exception.code, "PROCESS_UNKNOWN")
            probe.assert_called_once_with(55, 0)
            adb.assert_not_called()
            self.assertTrue(self.device.base.is_dir())
            self.assertTrue(self.device.file.exists())

    def test_reused_pid_or_foreign_user_refused(self):
        for ps in (
            f"{os.getuid()} Ss /bin/bash -c echo -avd harbor_1234567890abcdef -port 5680 -no-window -no-audio",
            f"{os.getuid() + 1} Ss {self.device.paths['emulator']} -avd harbor_1234567890abcdef -port 5680 -no-window -no-audio",
        ):
            with patch("simharbor.android_device.run", return_value=ps), patch.object(self.device, "adb") as adb:
                with self.assertRaises(Failure) as error:
                    self.device.down(remove=True)
                self.assertEqual(error.exception.code, "UNOWNED_DEVICE")
                self.assertTrue(self.device.base.is_dir())
                adb.assert_not_called()

    def test_exited_pid_distinct_from_failed_inspection(self):
        with (
            patch("simharbor.android_device.run", return_value=None),
            patch("simharbor.android_device.os.kill", side_effect=ProcessLookupError),
        ):
            self.assertFalse(self.device.running())

    def test_recovery_preserves_private_ports_and_rechecks_name(self):
        with (
            patch("simharbor.android_device.socket.socket") as sock,
            patch.object(self.device, "spawn") as spawn,
            patch.object(self.device, "server_running", return_value=True),
            patch.object(self.device, "running", return_value=True),
            patch.object(self.device, "adb", return_value="wrong-name\nOK") as adb,
            patch("simharbor.android_device.time.sleep"),
        ):
            spawn.return_value.poll.return_value = None
            with self.assertRaises(Failure) as exc:
                self.device.start_server(recover=True)
            self.assertEqual(exc.exception.code, "UNOWNED_DEVICE")
            sock.return_value.__enter__.return_value.bind.assert_called_once_with(("127.0.0.1", 52000))
            spawn.assert_called_once_with(
                "server",
                [self.device.paths["adb"], "-P", "52000", "--one-device", "emulator-5680", "server", "nodaemon"],
            )
            adb.assert_called_once_with("emu", "avd", "name", timeout=5, check=False)

    def test_lost_adb_recovery_works_for_boot_and_stop(self):
        with (
            patch.object(self.device, "running", return_value=True),
            patch.object(self.device, "server_running", return_value=False),
            patch.object(self.device, "start_server") as recover,
            patch.object(self.device, "command", side_effect=["device", "1", ""]),
        ):
            self.assertEqual(self.device.status()["state"], "adb-offline")
            self.device.boot()
            recover.assert_called_once_with(recover=True)
        with (
            patch.object(self.device, "running", side_effect=[True, False, False, False, False]),
            patch.object(self.device, "server_running", side_effect=[False, True, False, False]),
            patch.object(self.device, "start_server") as recover,
            patch.object(self.device, "command") as command,
            patch.object(self.device, "adb") as adb,
            patch("simharbor.android_device.time.sleep"),
        ):
            self.assertEqual(self.device.down()["state"], "stopped")
            recover.assert_called_once_with(recover=True)
            command.assert_called_once_with("emu", "kill", check=False)
            adb.assert_called_once_with("kill-server", check=False)

    def test_private_port_conflict_never_contacts_existing_server(self):
        with (
            patch("simharbor.android_device.socket.socket") as sock,
            patch.object(self.device, "adb") as adb,
            patch.object(self.device, "spawn") as spawn,
        ):
            sock.return_value.__enter__.return_value.bind.side_effect = OSError("busy")
            with self.assertRaises(Failure) as exc:
                self.device.start_server(recover=True)
            self.assertEqual(exc.exception.code, "ADB_PORT_BUSY")
            adb.assert_not_called()
            spawn.assert_not_called()

    def test_gradle_version_required_from_path(self):
        paths = {k: self.device.root / k for k in self.device.paths}
        with (
            patch("simharbor.android_device.tools", return_value=paths),
            patch("simharbor.android_device.os.access", return_value=True),
            patch("simharbor.android_device.run") as run,
        ):
            for text in ("Gradle 7.4.2", "Gradle 8.11.10", None, "error"):
                run.return_value = text
                report = android.doctor()
                self.assertFalse(report["ready"])
                self.assertIn("Gradle 8.11.1", report["missing"])
            run.return_value = "----\nGradle 8.11.1\n----"
            report = android.doctor()
            self.assertTrue(report["ready"])
            self.assertEqual(report["versions"]["gradle"], "8.11.1")
            self.assertEqual(report["gradleSource"], "PATH")
            self.assertIn("--offline", run.call_args.args[0])
