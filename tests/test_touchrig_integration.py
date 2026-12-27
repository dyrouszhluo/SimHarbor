import json
import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from simharbor import history, host, mcp, rig
from simharbor.client import GatewaySession, private_url
from simharbor.common import locked
from simharbor.errors import Failure
from simharbor.pairing import PairedSession, optional_operations
from simharbor.session import Session
from simharbor.workspace import EXCLUDES
from tests.base import Case


class ScopedIntegration(Case):
    def setUp(self):
        super().setUp()
        self.ios = Session("alpha")
        self.peer = Mock(
            identity=("emulator-id", "/private/project", "dev.example"), apk_only=False, touchrig_enabled=True
        )
        self.pair = PairedSession(self.ios, self.peer)

    def test_local_native_wrapper_and_projection(self):
        result = subprocess.run(
            [host.ROOT / "harbor", "touchrig", "--json", "describe"],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        info = json.loads(result.stdout)
        self.assertGreaterEqual(len(info["tools"]), 94)
        self.assertIn("android_inspect", result.stdout)
        self.assertIn("watch", result.stdout)
        self.assertIn("inspect", result.stdout)
        self.assertIn(".tools", EXCLUDES)
        self.assertIn(".touchrig", EXCLUDES)
        self.assertTrue((rig.ENGINE / "LICENSE").is_file())

    def test_mcp_debug_is_never_granted_by_pairing(self):
        limited = Session("alpha", {"device"})
        self.raises("INVALID_ARGUMENT", PairedSession, limited, self.peer)
        self.raises("UNAVAILABLE", limited.call, "touchrig.watch", {"operation": "start"})
        self.assertNotIn("harbor_inspect_app", mcp.tools(limited))
        self.assertNotIn("harbor_android_screen", mcp.tools(self.ios))
        self.assertIn("harbor_android_screen", mcp.tools(self.pair))
        self.assertIn("harbor_android_inspect_app", mcp.tools(self.pair))
        self.assertNotIn("harbor_android_inspect_app", mcp.tools(self.ios))
        self.assertIn("harbor_motion_check", mcp.tools(self.pair))
        self.assertIn("harbor_stream", mcp.tools(self.pair))
        self.assertNotIn(
            "android.touchrig.stream.connect",
            mcp.tools(limited)["harbor_call"]["inputSchema"]["properties"]["op"]["enum"],
        )

    def test_paired_catalog_closes_every_host_escape_hatch(self):
        with patch.object(self.ios, "call", return_value={"capabilities": {}, "plugins": {}}):
            data = self.pair.call("describe", {"schemas": True})
        self.assertEqual(data["platforms"], ["ios", "android"])
        self.assertEqual(set(data["capabilities"]), set(optional_operations()))
        self.assertTrue(data["plugins"]["android"]["touchrig"])
        self.assertNotIn("/private/project", json.dumps(data))
        for op, item in data["capabilities"].items():
            self.assertFalse(item["inputSchema"]["additionalProperties"], op)
            forbidden = {"serial", "package", "argv", "requestId"}
            if op != "android.touchrig.inspect":
                forbidden.add("path")
            self.assertFalse(forbidden & item["inputSchema"]["properties"].keys(), op)
        self.assertTrue(data["capabilities"]["android.touchrig.runtime.perform"]["writes"])
        self.assertFalse(data["capabilities"]["android.touchrig.stream.snapshot"]["writes"])
        self.peer.apk_only = True
        self.peer.touchrig_enabled = False
        narrow = PairedSession(self.ios, self.peer)
        self.assertNotIn("android.build", narrow.operations)
        self.assertFalse(any(op.startswith("android.touchrig.") for op in narrow.operations))
        self.raises("UNAVAILABLE", narrow.call, "android.touchrig.runtime.reset")

    def test_invalid_calls_fail_before_device_io(self):
        for name, args in (
            ("android.status", {"serial": "other"}),
            ("android.touchrig.runtime.reset", {"requestId": "d" * 32}),
            ("android.touchrig.stream.wait", {"where": {"a": 1}, "after": 0, "processInstance": "z" * 32}),
            ("touchrig.inspect", {"kind": "push", "sql": "select 1"}),
            ("touchrig.inspect", {"kind": "storage", "path": "../secret"}),
            ("android.touchrig.inspect", {"kind": "storage", "path": "/private/project"}),
            ("android.touchrig.inspect", {"kind": "database", "path": "db/a", "sql": "delete from t"}),
            ("android.touchrig.inspect", {"kind": "network", "seq": 1, "after": 1}),
            ("touchrig.stream", {"operation": "wait"}),
            ("touchrig.watch", {"operation": "report", "recordingId": "../something"}),
            ("touchrig.timeline", {"operation": "explain"}),
            ("touchrig.motion", {"recordingId": "e" * 32, "checks": [], "file": "secret"}),
        ):
            with self.subTest(name=name):
                self.raises("INVALID_ARGUMENT", self.pair.call, name, args)
        self.assertFalse(self.peer.mock_calls)

    def test_android_mutation_does_not_wait_for_ios_and_only_runs_once(self):
        op, args = "android.touchrig.runtime.perform", {"name": "mute"}
        self.peer.touchrig.return_value = {"snapshot": {"muted": True}}
        with locked("alpha"):
            first = self.pair.call(op, args, "toggle")
        self.assertFalse(first["replayed"])
        again = self.pair.call(op, args, "toggle")
        self.assertTrue(again["replayed"])
        self.assertEqual(again["requestId"], "toggle")
        self.peer.touchrig.assert_called_once()
        sdk_id = self.peer.touchrig.call_args.args[1]["requestId"]
        self.assertRegex(sdk_id, r"^[0-9a-f]{32}$")
        self.assertEqual(args, {"name": "mute"})
        self.peer.identity = ("new-avd", "/private/project", "dev.example")
        self.raises("REQUEST_CONFLICT", PairedSession(self.ios, self.peer).call, op, args, "toggle")
        self.assertEqual(len(history.events(self.state)["events"]), 1)

    def test_competing_receipts_are_atomic_and_nonblocking(self):
        started, done = threading.Event(), threading.Event()

        def slow():
            started.set()
            self.assertTrue(done.wait(timeout=5))
            return {"changed": True}

        def apply():
            return history.execute(self.state, "android.tap", {"target": "clip"}, "key", slow)

        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(apply)
            try:
                self.assertTrue(started.wait(timeout=5))
                self.raises("OUTCOME_UNKNOWN", apply)
                self.raises("REQUEST_CONFLICT", history.execute, self.state, "ui.tap", {}, "key", slow)
                self.assertFalse(history.execute(self.state, "ui.tap", {}, "other", dict)["replayed"])
            finally:
                done.set()
            self.assertFalse(pending.result()["replayed"])
        self.assertTrue(apply()["replayed"])

    def test_unknown_android_outcomes_retained_and_redacted(self):
        self.peer.touchrig.side_effect = Failure("SDK_NO_RECEIPT", "private path", 4, written="unknown")
        for _ in range(2):
            error = self.raises("SDK_NO_RECEIPT", self.pair.call, "android.touchrig.runtime.reset", {}, "lost")
            self.assertNotIn("private", str(error))
            self.assertEqual(error.details["written"], "unknown")
        self.peer.touchrig.assert_called_once()

    def test_local_and_forwarded_observations_are_scoped(self):
        info = {
            "protocol": "simharbor/v1",
            "scopes": ["device"],
            "capabilities": {"describe": {}, "unknown": {}, "android.status": {}, "touchrig.watch": {}},
        }
        with patch.object(GatewaySession, "call", return_value=info):
            session = GatewaySession("http://127.0.0.1:7451/#testing")
        self.assertEqual(set(session.operations), {"describe"})
        self.assertNotIn("harbor_android_screen", mcp.tools(session))
        self.raises("UNKNOWN_TOOL", mcp.invoke, session, "harbor_watch", {"operation": "list"})

    def test_private_console_links_never_follow_symlinks_or_use_shared_files(self):
        link = self.root / "console"
        value = "http://127.0.0.1:7418/#example"
        link.write_text(value + "\n")
        link.chmod(0o600)
        self.assertEqual(private_url(link), value)
        other = self.root / "alias"
        other.symlink_to(link)
        with self.assertRaises(OSError):
            private_url(other)
        link.chmod(0o644)
        self.raises("INVALID_ARGUMENT", private_url, link)
        link.chmod(0o600)
        link.write_text(value + "\n" + value)
        self.raises("INVALID_ARGUMENT", private_url, link)
        self.assertEqual(os.stat(link).st_mode & 0o077, 0)
