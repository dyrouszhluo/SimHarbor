import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from simharbor import android_debug, cloud_debug
from simharbor.android_device import tools
from simharbor.errors import Failure


class LLDBTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.results = {
            "status": {"state": "detached"},
            "attach": {"state": "stopped", "stopId": "private-stop"},
            "threads": {"threads": [{"id": 42}, {"id": 56}]},
            "stack": {
                "frames": [
                    {"id": 6, "name": "mach_msg"},
                    {"id": 7, "name": "Editor.split(secret:)", "path": "Sources/Editor.swift", "line": 34},
                    {"id": 8, "name": "tokenValue", "path": "/private/Secret.swift", "line": 9},
                ]
            },
            "scopes": {"scopes": [{"variablesReference": 77}]},
            "variables": {"variables": [{"name": "token", "value": "private"}]},
            "continue": {"state": "running"},
            "detach": {"state": "detached"},
            "app.status": {"state": "running", "pid": 42},
        }
        self.actions = []

        def invoke(name, args=None):
            action = args["action"] if name == "debug" else name
            self.actions.append(action)
            result = self.results[action]
            if isinstance(result, Failure):
                raise result
            return result

        self.session.call.side_effect = invoke

    def test_one_stop_no_paths_argument_names_values_or_ids(self):
        result = cloud_debug.ios(self.session)
        self.assertEqual(
            result,
            {
                "backend": "lldb-dap",
                "state": "stopped",
                "threads": 2,
                "frames": [
                    {"name": "mach_msg"},
                    {"name": "split", "file": "Editor.swift", "line": 34},
                    {"name": "unknown"},
                ],
                "variables": 1,
                "resumed": True,
                "detached": True,
            },
        )
        for action in ("threads", "stack", "scopes", "variables", "continue"):
            params = self.session.call.call_args_list[self.actions.index(action)].args[1]["params"]
            self.assertEqual(params["stopId"], "private-stop")
        self.assertEqual(self.actions[-3:], ["continue", "detach", "app.status"])

    def test_unavailable_symbols_do_not_imply_variable_data(self):
        self.results["scopes"] = {"scopes": []}
        self.assertIsNone(cloud_debug.ios(self.session)["variables"])
        self.assertNotIn("variables", self.actions)

    def test_leave_existing_debugger_alone(self):
        self.results["status"] = {"state": "running"}
        with self.assertRaises(Failure):
            cloud_debug.ios(self.session)
        self.assertEqual(self.actions, ["status"])

    def test_workspace_jobs_wait_longer_for_the_same_lldb_request_and_disconnect(self):
        from simharbor.touchrig import debugger

        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(debugger, "_identity"),
            patch.object(debugger.time, "monotonic", return_value=10),
        ):
            app = Path(temp) / "dummy"
            app.write_text("")
            for flag, read, disconnect in ((False, 4, 1), (True, 20, 20)):
                d = debugger.Debugger(Path(temp), 91, app, Mock(), workspace_job=flag)
                with patch.object(d, "_invoke") as invoke:
                    d.invoke("pause", {})
                    invoke.assert_called_once_with("pause", {}, 10 + read)
                current = d._adapter = Mock()
                with patch.object(d, "_resume_detached"):
                    d._close_adapter(strict=True)
                self.assertEqual(current.request.call_args.args[-1], 10 + disconnect)
                current.request.assert_called_once()
                current.close.assert_called_once()
                cleanup = d._adapter = Mock()
                with patch.object(d, "_resume_detached"):
                    d._close_adapter()
                self.assertEqual(cleanup.request.call_args.args[-1], 10 + debugger.CLEANUP_TIMEOUT)

    def test_split_acknowledged_by_the_app_after_continue_before_strict_detach(self):
        self.results["stack"]["frames"].pop(0)
        self.results["runtime.wait"] = {"matched": True, "observed": {"storage.parts": 2}}
        with patch.object(cloud_debug, "_ios_split", return_value=(self.results["attach"], 34)):
            result = cloud_debug.ios(self.session, split=True)
        self.assertTrue(result["detached"])
        self.assertEqual(self.actions[-4:], ["continue", "runtime.wait", "detach", "app.status"])
        self.assertIn(
            call("runtime.wait", {"where": {"storage.parts": 2}, "timeoutMs": 15000}),
            self.session.call.call_args_list,
        )

    def test_unconfirmed_split_or_detach_cannot_publish_a_debug_receipt(self):
        self.results["stack"]["frames"].pop(0)
        for ack, detach, code in (
            ({}, {"state": "detached"}, "DEBUG_MISMATCH"),
            (Failure("ASSERTION_FAILED", "tap incomplete", 1), {"state": "detached"}, "ASSERTION_FAILED"),
            (
                {"matched": True, "observed": {"storage.parts": 2}},
                Failure("DEBUGGER_TIMEOUT", "disconnect", 3),
                "DEBUGGER_TIMEOUT",
            ),
        ):
            self.actions.clear()
            self.results.update({"runtime.wait": ack, "detach": detach})
            with patch.object(cloud_debug, "_ios_split", return_value=(self.results["attach"], 34)) as tap:
                with self.assertRaises(Failure) as exc:
                    cloud_debug.ios(self.session, split=True)
            self.assertEqual(exc.exception.code, code)
            if code == "DEBUGGER_TIMEOUT":
                self.assertEqual(exc.exception.details["debugAction"], "detach")
            tap.assert_called_once()
            self.assertEqual(self.actions[-3:], ["continue", "runtime.wait", "detach"])
            self.assertEqual(self.actions.count("continue"), 1)

    def test_timeout_identifies_the_lldb_request_without_retrying(self):
        self.results["variables"] = Failure("DEBUGGER_TIMEOUT", "private", 3)
        with self.assertRaises(Failure) as error:
            cloud_debug.ios(self.session)
        self.assertEqual(error.exception.details["debugAction"], "variables")
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(self.actions.count("variables"), 1)
        self.assertEqual(self.actions[-2:], ["continue", "detach"])

    def test_detach_on_stale_stop_incomplete_observation_or_lost_resume(self):
        for action, result in (
            ("stack", Failure("DEBUGGER_STALE_STOP", "stale")),
            ("stack", {"frames": []}),
            ("continue", Failure("WORKER_NO_RECEIPT", "lost")),
            ("continue", {"state": "stopped"}),
            ("detach", {"state": "running"}),
            ("app.status", {"state": "exited"}),
        ):
            with (
                self.subTest(action=action),
                patch.dict(self.results, {action: result}),
                self.assertRaises(Failure),
            ):
                self.actions.clear()
                cloud_debug.ios(self.session)
            self.assertEqual(self.actions.count("continue"), 1)
            self.assertEqual(self.actions.count("detach"), 1)


class JDITests(unittest.TestCase):
    def setUp(self):
        self.device = Mock(serial="emulator-5678", state={"package": "dev.harbor"}, paths={"jdk": Path("/jdk")})
        patcher = patch.object(android_debug, "identity", return_value=("987", "10001"))
        self.identity = patcher.start()
        self.addCleanup(patcher.stop)
        self.forward("51002")

    def forward(self, port):
        mapping = f"emulator-5678 tcp:{port} jdwp:987"
        self.device.command.side_effect = [port, mapping, mapping, "", ""]

    @patch("simharbor.cloud_debug.subprocess.run")
    def test_recheck_target_before_attachment_and_cleanup(self, run):
        self.identity.side_effect = [("987", "10001"), ("988", "10001")]
        with self.assertRaisesRegex(Failure, "restarted"):
            cloud_debug.android(self.device)
        self.assertEqual(run.call_count, 1)
        self.assertIn(call("forward", "--remove", "tcp:51002"), self.device.command.call_args_list)

    @patch("simharbor.cloud_debug.subprocess.run")
    def test_timeout_removes_owned_forward_without_diagnostics(self, run):
        run.side_effect = [Mock(), subprocess.TimeoutExpired("/private/tool", 15)]
        with self.assertRaises(Failure) as caught:
            cloud_debug.android(self.device)
        self.assertEqual(caught.exception.code, "DEBUG_TIMEOUT")
        self.assertNotIn("private", str(caught.exception.public()))
        self.assertIn(call("forward", "--remove", "tcp:51002"), self.device.command.call_args_list)

    @patch("simharbor.cloud_debug._jdi")
    def test_no_receipt_on_partial_output_excess_frames_or_a_restart(self, observe):
        row = b"main\tProject.java\t56\n"
        for data in (b"2\n" + row + b"0\n", b"2\n0\nDETACHED\n", b"2\n" + row * 25 + b"0\nDETACHED\n"):
            observe.return_value = data
            with self.assertRaises(Failure):
                cloud_debug.android(self.device)
        observe.return_value = b"2\n" + row + b"0\nDETACHED\n"
        self.identity.side_effect = [("987", "10001"), ("987", "10002")]
        with self.assertRaisesRegex(Failure, "restarted"):
            cloud_debug.android(self.device)

    @unittest.skipUnless(os.getenv("SIMHARBOR_TEST_JDI") == "1", "opt-in disposable loopback JVM")
    def test_real_jdi_stack_and_resumption(self):
        self.device.paths = tools()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "Probe.java"
            source.write_text("""package dev.harbor;
class Probe {
    public static void main(String[] args) throws Exception {
        String token = "private";
        System.out.println("READY");
        System.in.read();
        System.out.println("RESUMED");
    }
}
""")
            subprocess.run(
                [self.device.paths["javac"], "-g", "-proc:none", "-d", directory, source], check=True, timeout=30
            )
            command = [
                self.device.paths["java"],
                "-Djava.awt.headless=true",
                "-agentlib:jdwp=transport=dt_socket,address=127.0.0.1:0,server=y,suspend=n",
                "-cp",
                directory,
                "dev.harbor.Probe",
            ]
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
                try:
                    self.forward(proc.stdout.readline().decode().split()[-1])
                    self.assertEqual(proc.stdout.readline().strip(), b"READY")
                    result = cloud_debug.android(self.device)
                    self.assertEqual(result["backend"], "jdi-jdwp")
                    self.assertEqual(result["state"], "stopped")
                    self.assertTrue(result["resumed"] and result["detached"] and result["forwardRemoved"])
                    self.assertIn({"name": "main", "file": "Probe.java", "line": 6}, result["frames"])
                    self.assertEqual(result["variables"], 2)
                    self.assertNotIn("private", str(result))
                    self.assertIn(b"RESUMED", proc.communicate(b"x", timeout=5)[0])
                finally:
                    if proc.poll() is None:
                        proc.kill()
