import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from simharbor import android_debug as debug
from simharbor.android_device import tools
from simharbor.errors import Failure

PACKAGE = "dev.harbor"
LOCATION = PACKAGE + ".Project:120"


class BreakpointTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock(serial="emulator-5678", state={"package": PACKAGE}, paths={"jdk": Path("/test/jdk")})

    def test_only_local_class_and_plain_target(self):
        for at, target in (
            ("com.other.Project:120", "foo"),
            ("dev.harbor2.Project:1", "foo"),
            ("dev.harbor.Project:-5", "foo"),
            (LOCATION, "foo; rm"),
            (LOCATION, "../../file"),
        ):
            with self.assertRaises(Failure):
                debug.debug(self.device, at, target)
        self.device.command.assert_not_called()

    @patch("simharbor.android.foreground", return_value=PACKAGE)
    def test_pid_must_match_debuggable_uid_and_name(self, foreground):
        for ps in ("UID NAME\n10223 dev.harbor", "UID NAME\n10101 dev.else", ""):
            self.device.command.side_effect = ["987", "10101", ps]
            with self.assertRaisesRegex(Failure, "process"):
                debug.identity(self.device)

    def test_forward_never_removed_when_rebound(self):
        self.device.command.side_effect = [
            "51002",
            "emulator-5678 tcp:51002 jdwp:987",
            "emulator-5678 tcp:51002 jdwp:111",
        ]
        with debug.forward(self.device, "987") as port:
            self.assertEqual("51002", port)
        self.assertNotIn(call("forward", "--remove", "tcp:51002"), self.device.command.call_args_list)

    def test_cleanup_even_when_helper_fails(self):
        mapping = "emulator-5678 tcp:51002 jdwp:987"
        self.device.command.side_effect = ["51002", mapping, mapping, "", ""]
        with self.assertRaisesRegex(Failure, "probe"), debug.forward(self.device, "987"):
            raise Failure("TEST", "probe")
        self.assertIn(call("forward", "--remove", "tcp:51002"), self.device.command.call_args_list)

    @patch("simharbor.android_debug.identity")
    @patch("simharbor.android.interact")
    @patch("simharbor.android_debug.inspect")
    def test_restarted_app_cancels_tap_and_cleans_forward(self, inspect, interact, identity):
        identity.side_effect = [("987", "10101"), ("987", "10101"), ("334", "10101")]
        inspect.side_effect = lambda *args: args[-1]()
        mapping = "emulator-5678 tcp:51002 jdwp:987"
        self.device.command.side_effect = ["51002", mapping, mapping, "", ""]
        with self.assertRaises(Failure) as exc:
            debug.debug(self.device, LOCATION, "tool_split")
        self.assertFalse(exc.exception.details["tapAttempted"])
        self.assertIn(call("forward", "--remove", "tcp:51002"), self.device.command.call_args_list)
        self.assertFalse(any(c.args[:3] == ("shell", "input", "tap") for c in self.device.command.call_args_list))

    def test_no_foreign_frames_or_unconfirmed_hits(self):
        with self.assertRaises(Failure):
            debug.result(["FRAME\tother.App\tmain\t120", "HIT"], PACKAGE, "dev.harbor.Project", 120)
        for reason in ("NOT_HIT", "NO_LINE", "CLASS_NOT_READY", "JDI_FAILED"):
            with self.assertRaises(Failure) as exc:
                debug.result([reason], PACKAGE, "dev.harbor.Project", 120)
            self.assertEqual(exc.exception.code, reason)

    @unittest.skipUnless(os.environ.get("SIMHARBOR_TEST_JDI") == "1", "opt-in isolated Java debug process")
    def test_real_jdi_resumes_and_filters_data(self):
        jdk = tools()["jdk"]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "Probe.java"
            source.write_text("""package dev.harbor;
class Probe {
    public static void main(String[] args) throws Exception {
        System.out.println("START");
        System.in.read();
        split(4, 8000L, "private");
        System.in.read();
    }
    static void split(int count, long duration, String privateData) {
        int pin = 123;
        long cut = duration / count;
        System.out.println(cut);
    }
}
""")
            subprocess.run([jdk / "bin/javac", "-g", "-d", directory, source], check=True, timeout=30)
            command = [
                jdk / "bin/java",
                "-Djava.awt.headless=true",
                "-agentlib:jdwp=transport=dt_socket,address=127.0.0.1:0,server=y,suspend=n",
                "-cp",
                directory,
                "dev.harbor.Probe",
            ]
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
                try:
                    port = proc.stdout.readline().decode().split()[-1]
                    self.assertEqual(proc.stdout.readline().strip(), b"START")

                    def trigger():
                        proc.stdin.write(b"1")
                        proc.stdin.flush()

                    observation = debug.inspect(jdk, port, PACKAGE, "dev.harbor.Probe", 12, trigger)
                    self.assertTrue(observation["resumed"])
                    self.assertEqual(observation["frames"][0]["method"], "split")
                    self.assertEqual(
                        {v["name"]: v["value"] for v in observation["numbers"]},
                        {"count": 4, "duration": 8000, "cut": 2000},
                    )
                    # Let JDWP finish detaching before the disposable VM exits.
                    self.assertIn(b"2000", proc.communicate(b"x", timeout=5)[0])
                finally:
                    if proc.poll() is None:
                        proc.kill()
