"""Exercise the real broker, loopback protocol and checkpoint files without starting a device."""

import hmac
import json
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from simharbor import devices, ios_touchrig, runtime, worker
from simharbor.common import encode, write_json
from simharbor.errors import Failure
from tests.base import Case

BUNDLE = "dev.example.Demo"
PID = 965
INSTANCE = "c" * 32


def snapshot(route="home"):
    return {
        "route": route,
        "login": {"status": "signed-out", "alias": None},
        "actions": ["open"],
        "actionSpecs": {"open": {"page": ["home", "detail"]}},
        "storage": {"token": "private", "count": 1},
        "logs": [],
        "network": {},
    }


def recording(identity):
    rows = [
        {
            "type": "header",
            "version": 1,
            "recordingId": identity,
            "durationMs": 1000,
            "unit": "pt",
            "screen": [320, 600],
            "scale": 2,
            "targets": ["panel"],
        },
        {
            "type": "frame",
            "i": 0,
            "t": 0,
            "add": [
                {
                    "n": 1,
                    "p": None,
                    "c": "Panel",
                    "id": "panel",
                    "target": 0,
                    "m": {"pos": [15, 35], "bounds": [0, 0, 20, 20]},
                    "q": {},
                }
            ],
        },
        {"type": "frame", "i": 1, "t": 16, "set": [{"n": 1, "m": {"pos": [40, 35]}}]},
        {
            "type": "end",
            "reason": "stopped",
            "samples": 2,
            "t": 16,
            "changedFrames": 2,
            "maxSampleMs": 1,
            "meanSampleMs": 0.5,
        },
    ]
    return "".join(encode(line) + "\n" for line in rows)


def wait_for(check):
    end = time.monotonic() + 3
    while not check():
        if time.monotonic() > end:
            raise AssertionError("Timed out awaiting test SDK state.")
        time.sleep(0.005)


class IOSStreamTests(Case):
    def setUp(self):
        super().setUp()
        self.docs = self.root / "Documents"
        self.docs.mkdir()
        binary = self.root / "Demo"
        binary.write_bytes(b"Darwin executable fixture")
        self.state["installed"] = {
            "bundleId": BUNDLE,
            "buildId": "test",
            "executable": "Demo",
            "binary": runtime.binary_digest(binary),
        }
        self.state["config"]["touchrig"] = ["runtime", "gatt"]
        devices.save(self.state)
        for mock in (
            patch.object(runtime, "container", return_value=self.root),
            patch.object(runtime, "_identity", return_value=(1, 2)),
            patch.object(runtime, "alive", return_value=True),
            patch.object(runtime, "sim", side_effect=self.simctl),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.pool.shutdown)
        self.directory = ios_touchrig.recording_dir(self.state)
        self.broker = worker.Broker(self.state["name"], self.state["id"])
        self.server = threading.Thread(target=self.broker.serve, daemon=True)
        self.server.start()
        wait_for((self.directory / "worker.json").exists)
        self.addCleanup(self.close)

    def simctl(self, command, *args, **options):
        if command == "terminate":
            return ""
        self.assertEqual(command, "launch")
        self.env = options["env"]
        self.key = self.env["SIMCTL_CHILD_APPLOOP_STREAM_KEY"]
        self.port = int(self.env["SIMCTL_CHILD_APPLOOP_STREAM_PORT"])
        self.assertNotIn(self.key, str(args))
        return f"{BUNDLE}: {PID}"

    def close(self):
        worker.rpc(self.state, "close")
        self.server.join(3)
        self.assertFalse(self.server.is_alive())

    def call(self, op, **params):
        return ios_touchrig.invoke(self.state, f"touchrig.{op}", params)

    def connect(self, pid=PID):
        client = socket.create_connection(("127.0.0.1", self.port), 3)
        self.addCleanup(client.close)
        self.client = client
        self.wire = client.makefile("rwb", buffering=0)
        self.addCleanup(self.wire.close)
        nonce = uuid.uuid4().hex
        self.send(
            type="hello", version=1, platform="ios", pid=pid, processInstance=INSTANCE, appId=BUNDLE, nonce=nonce
        )
        if pid != PID:
            self.assertFalse(self.wire.readline())
            return
        challenge = self.receive()
        transcript = f"{nonce}:{challenge['nonce']}:{INSTANCE}:{PID}:ios:{BUNDLE}"
        self.assertEqual(
            challenge["proof"], hmac.digest(self.key.encode(), ("host:" + transcript).encode(), "sha256").hex()
        )
        self.send(
            type="auth", proof=hmac.digest(self.key.encode(), ("app:" + transcript).encode(), "sha256").hex()
        )
        self.send(type="state", seq=1, snapshot=snapshot())
        wait_for(lambda: self.broker.touchrig.stream.connected)

    def send(self, **packet):
        self.wire.write((encode(packet) + "\n").encode())

    def receive(self):
        return json.loads(self.wire.readline())

    def test_stream_private_credentials_pid_generation_and_gap(self):
        result = runtime.launch(self.state, env={"DEMO": "1"}, arguments=["--literal"], wait=True)
        self.assertEqual(self.env["SIMCTL_CHILD_DEMO"], "1")
        self.assertEqual(self.env["SIMCTL_CHILD_APPLOOP_GATT"], "1")
        self.connect(PID + 1)
        self.assertFalse(ios_touchrig.availability(self.state)["touchrig.stream"])
        self.connect()
        self.assertTrue(all(ios_touchrig.availability(self.state).values()))
        baseline = self.call("stream", operation="snapshot")
        self.assertEqual(baseline["snapshot"]["storage"], {"count": 1})
        cursor = {"after": baseline["seq"], "processInstance": baseline["processInstance"]}
        self.send(type="state", seq=2, snapshot=snapshot("detail"))
        wait = self.call("stream", operation="wait", where={"route": "detail"}, **cursor)
        self.assertTrue(wait["matched"])
        self.assertEqual(
            self.call("stream", operation="changes", **cursor)["events"][0]["changes"], {"route": "detail"}
        )
        self.assertTrue(self.call("stream", operation="changes", after=1, processInstance="0" * 32)["gap"])
        self.assertNotIn(self.key, encode([result, self.state, baseline, devices.load("alpha")]))
        prior, key, port = dict(self.state), self.key, self.port
        runtime.launch(self.state)
        self.assertNotEqual(key, self.key)
        self.assertFalse(self.wire.readline())
        self.raises("TARGET_MISMATCH", ios_touchrig.invoke, prior, "touchrig.stream", {"operation": "status"})
        self.assertIsNone(self.call("stream", operation="snapshot")["snapshot"])
        worker.rpc(self.state, "unbind")
        for endpoint in (port, self.port):
            with self.assertRaises(OSError):
                socket.create_connection(("127.0.0.1", endpoint), 1)

    def test_current_state_after_history_rollover_requires_exact_cursor_confirmation(self):
        from simharbor import workspace_native

        runtime.launch(self.state)
        self.connect()
        for i in range(2, 69):
            update = snapshot("detail")
            update["storage"]["count"] = i
            self.send(type="state", seq=i, snapshot=update)
        wait_for(lambda: self.broker.touchrig.stream.status()["seq"] == 68)

        def read():
            return self.call("stream", operation="snapshot")

        def changes(cursor):
            return self.call("stream", operation="changes", **cursor)

        self.assertTrue(read()["gap"])
        self.assertTrue(changes({"after": 1, "processInstance": INSTANCE})["gap"])
        self.raises("STREAM_UNAVAILABLE", workspace_native.observe, {}, {}, read)
        report, files = {}, {}
        workspace_native.observe(report, files, read, changes=changes)
        self.assertTrue(report["touchrig"]["resynced"])
        self.assertEqual(report["touchrig"]["seq"], 68)
        self.assertEqual(json.loads(files["touchrig.json"])["storage"], {"count": 68})
        self.assertTrue(changes({"after": 1, "processInstance": INSTANCE})["gap"])

    def test_expired_resume_wait_has_specific_diagnostics(self):
        runtime.launch(self.state)
        launch = self.broker.touchrig
        with patch.object(launch.stream, "status", return_value={"state": "stale", "staleReason": "resuming"}):
            with self.assertRaisesRegex(Failure, "after debugger resume"):
                launch.ready(0)
        with patch.object(launch.stream, "status", return_value={"state": "disconnected"}):
            with self.assertRaisesRegex(Failure, "did not reconnect"):
                launch.ready(0)

    def test_runtime_actions_and_persisted_timeline(self):
        runtime.launch(self.state)
        self.connect()
        future = self.pool.submit(
            runtime.sdk, self.state, "runtime", "perform", {"name": "open", "args": {"page": "detail"}}
        )
        req = self.receive()
        self.assertEqual(req["action"], "perform")
        updated = snapshot("detail")
        updated["logs"] = [
            {"event": "opened", "sequence": 1, "fields": {}, "level": "info", "traceId": req["id"]}
        ]
        self.send(type="state", seq=2, snapshot=updated)
        self.send(type="reply", id=req["id"], ok=True, snapshot=updated)
        self.assertEqual(future.result(3)["actionSpecs"], updated["actionSpecs"])
        ui = self.broker.ui = Mock(bundle=BUNDLE, pid=PID)
        ui.process.poll.return_value = None
        ui.execute.return_value = {"ok": True}
        worker.rpc(
            self.state, "ui", command={"action": "tap", "target": "go.home", "label": "local private text"}
        )
        ui.execute.side_effect = Failure("TARGET_NOT_FOUND", "local private text")
        self.raises(
            "TARGET_NOT_FOUND", worker.rpc, self.state, "ui", command={"action": "tap", "target": "missing"}
        )
        self.close()
        self.assertTrue(ios_touchrig.availability(self.state)["touchrig.timeline"])
        log = self.call("timeline", operation="list")
        self.assertTrue(any(e.get("args", {}).get("target") == "go.home" for e in log["events"]))
        self.assertNotIn("local private text", encode(log))
        self.assertNotIn(self.key, encode(log))
        self.assertEqual(self.call("timeline", operation="incident")["incident"]["reason"], "TARGET_NOT_FOUND")
        explain = self.call("timeline", operation="explain", actionId=req["id"])
        self.assertIn("explicit", [e["association"] for e in explain["evidence"]])

    def test_all_inspection_kinds_and_validation(self):
        runtime.launch(self.state)
        self.connect()
        for kind, args, result in (
            (
                "process",
                {},
                {"uptimeMs": 12, "thermal": "nominal", "lowPower": False, "memory": None, "cpu": None},
            ),
            (
                "screen",
                {},
                {
                    "top": None,
                    "firstResponder": None,
                    "style": "light",
                    "textSize": "M",
                    "orientation": "portrait",
                    "size": [350, 800],
                    "controllers": [],
                },
            ),
            ("storage", {"key": "count"}, {"key": "count", "type": "integer", "value": 3}),
            (
                "push",
                {},
                {"authorization": None, "registered": None, "delivered": None, "pending": None, "received": []},
            ),
            ("database", {}, {"databases": []}),
            ("network", {}, {"enabled": True, "requests": [], "dropped": 0, "nextAfter": 0}),
            (
                "push",
                {},
                {"authorization": "denied", "registered": False, "delivered": [], "pending": [], "received": []},
            ),
        ):
            future = self.pool.submit(self.call, "inspect", kind=kind, **args)
            req = self.receive()
            self.assertEqual(req["kind"], kind)
            self.assertEqual(req["params"], args)
            self.send(type="inspection", id=req["id"], kind=kind, result=result)
            self.assertEqual(future.result(3), result)
        future = self.pool.submit(self.call, "inspect", kind="screen")
        self.send(type="inspection", id=self.receive()["id"], kind="screen", result={"unexpected": self.key})
        self.raises("INSPECT_INVALID", future.result, 3)
        self.raises("INVALID_ARGUMENT", self.call, "inspect", kind="database", sql="select 1")
        self.raises("INVALID_ARGUMENT", self.call, "stream", operation="wait", where={"route": "detail"})
        self.raises("INVALID_ARGUMENT", self.call, "watch", operation="start", durationMs=60000)
        self.broker.debugger_event({"state": "stopped", "reason": "breakpoint"})
        self.raises("DEBUGGER_STOPPED", self.call, "inspect", kind="process")
        self.assertEqual(self.call("stream", operation="status")["state"], "paused")

    def test_private_session_data_and_replaced_documents_are_rejected(self):
        runtime.launch(self.state)
        self.connect()
        with patch.object(runtime, "sim", return_value=f"APPLOOP_STREAM_KEY={self.key}"):
            self.assertNotIn(self.key, encode(runtime.logs(self.state)))
        request = self.pool.submit(self.call, "inspect", kind="storage", key="count")
        self.send(
            type="inspection",
            id=self.receive()["id"],
            kind="storage",
            result={"key": "count", "type": "string", "value": self.key},
        )
        error = self.raises("SDK_INVALID", request.result, 3)
        self.assertNotIn(self.key, encode(error.public()))
        self.docs.rename(self.root / "old")
        folder = self.docs / "AppLoopWatch"
        folder.mkdir(parents=True)
        identity = "5" * 32
        source = folder / (identity + ".jsonl")
        source.write_text(recording(identity))
        self.assertEqual(self.call("watch", operation="list")["recordings"], [])
        self.assertTrue(source.is_file())

    def test_app_exit_during_watch_keeps_interrupted_frames(self):
        runtime.launch(self.state)
        self.connect()
        future = self.pool.submit(self.call, "watch", operation="start", targets=["panel"])
        start = self.receive()
        identity = start["params"]["recordingId"]
        result = {"recordingId": identity, "state": "recording", "samples": 0, "changedFrames": 0}
        self.send(type="watch", id=start["id"], result=result)
        self.assertEqual(future.result(3), result)
        folder = self.docs / "AppLoopWatch"
        folder.mkdir()
        source = folder / (identity + ".jsonl")
        source.write_text(recording(identity).rsplit("\n", 2)[0] + "\n")
        self.assertEqual(self.call("watch", operation="list")["recordings"], [])
        with patch.object(runtime, "alive", return_value=False):
            worker.debug(self.state)
            self.assertIsNone(self.broker.touchrig)
        self.assertEqual(self.call("watch", operation="list")["recordings"][0]["reason"], "interrupted")
        self.assertEqual(len(self.call("watch", operation="frames", node="#1")["frames"]), 2)

    def test_watch_records_and_retained_queries_after_termination(self):
        runtime.launch(self.state)
        self.connect()
        future = self.pool.submit(self.call, "watch", operation="start", targets=["panel"], durationMs=1000)
        start = self.receive()
        identity = start["params"]["recordingId"]
        result = {"recordingId": identity, "state": "recording", "samples": 0, "changedFrames": 0}
        self.send(type="watch", id=start["id"], result=result)
        self.assertEqual(future.result(3), result)
        future = self.pool.submit(self.call, "watch", operation="stop")
        stop = self.receive()
        self.assertEqual(stop["params"]["recordingId"], identity)
        folder = self.docs / "AppLoopWatch"
        folder.mkdir()
        name = identity + ".jsonl"
        (folder / name).write_text(recording(identity))
        self.send(
            type="watch", id=stop["id"], result={**result, "state": "finished", "samples": 2, "changedFrames": 2}
        )
        self.assertEqual(future.result(3)["recordingId"], identity)
        runtime.terminate(self.state)
        self.assertFalse((folder / name).exists())
        self.assertEqual((self.directory / "watch" / name).stat().st_mode & 0o777, 0o600)
        self.assertTrue(ios_touchrig.availability(self.state)["touchrig.watch"])
        self.assertEqual(self.call("watch", operation="list")["recordings"][0]["changedFrames"], 2)
        for op, args in (
            ("report", {}),
            ("tree", {"atMs": 0}),
            ("frames", {"node": "#1"}),
            ("compare", {"nodes": ["#1", "panel"]}),
        ):
            self.assertEqual(self.call("watch", operation=op, **args)["recordingId"], identity)
        self.raises("INVALID_ARGUMENT", self.call, "watch", operation="report", recordingId="../../private")

    def test_no_replay_to_mailbox_after_stream_disconnect(self):
        runtime.launch(self.state)
        self.connect()
        box = self.docs / "AppLoopRuntime"
        box.mkdir()
        write_json(box / "ready.json", {"version": 1})
        pending = self.pool.submit(runtime.sdk, self.state, "runtime", "reset", timeout=0.4)
        self.assertEqual(self.receive()["action"], "reset")
        self.client.shutdown(socket.SHUT_RDWR)
        exc = self.raises("SDK_NO_RECEIPT", pending.result, 3)
        self.assertEqual(exc.details["written"], "unknown")
        self.assertFalse((box / "request.json").exists())
        with patch.object(runtime, "alive", return_value=False):
            self.assertFalse(ios_touchrig.availability(self.state)["touchrig.stream"])
            self.assertIsNone(self.broker.touchrig)
        self.assertEqual(self.call("timeline", operation="incident")["incident"]["reason"], "APP_EXITED")

    def test_legacy_app_requires_current_mailbox(self):
        box = self.docs / "AppLoopRuntime"
        box.mkdir()
        write_json(box / "ready.json", {"version": 1})
        runtime.launch(self.state)
        self.raises("SDK_UNAVAILABLE", runtime.sdk, self.state, "runtime", timeout=0.1)
        write_json(box / "ready.json", {"version": 1})
        future = self.pool.submit(runtime.sdk, self.state, "runtime")
        path = box / "request.json"
        wait_for(path.exists)
        write_json(
            box / "response.json", {"id": json.loads(path.read_bytes())["id"], "ok": True, "snapshot": snapshot()}
        )
        self.assertEqual(future.result(3)["route"], "home")
        self.assertFalse(ios_touchrig.availability(self.state)["touchrig.inspect"])

    def test_no_opt_in_launch_and_failed_launch(self):
        self.state["config"]["touchrig"] = ["gatt"]
        devices.save(self.state)
        with patch.object(runtime, "sim", return_value=f"{BUNDLE}: {PID}") as sim:
            runtime.launch(self.state)
            self.assertEqual(sim.call_args.kwargs["env"], {"SIMCTL_CHILD_APPLOOP_GATT": "1"})
        self.assertFalse(any(ios_touchrig.availability(self.state).values()))
        self.raises("SDK_DISABLED", self.call, "inspect", kind="process")
        self.state["config"]["touchrig"].append("runtime")
        devices.save(self.state)

        def fail(*args, **kwargs):
            self.simctl(*args, **kwargs)
            raise Failure("COMMAND_FAILED", "simctl failed.", 4, detail=self.key)

        with patch.object(runtime, "sim", side_effect=fail):
            failure = self.raises("COMMAND_FAILED", runtime.launch, self.state)
        self.assertNotIn(self.key, encode(failure.public()))
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.port), 1)
