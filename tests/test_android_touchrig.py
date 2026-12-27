"""The AVD is simulated. The stream, SDK handshake, action journal and timeline are real."""

import hmac
import json
import os
import socket
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from simharbor import android, android_apk, android_mcp
from simharbor import android_touchrig as rig
from simharbor.android_console import AndroidConsole
from simharbor.android_device import Device
from simharbor.android_touchrig_worker import PrivateTransport, _dispatch, _serve
from simharbor.cli import parser
from simharbor.common import write_json
from simharbor.errors import Failure
from vendor.touchrig.apploop import android_stream, android_wire
from vendor.touchrig.apploop.extension_api import Fault

PACKAGE = "dev.simharbor.cutleaf"
INSTANCE = "a" * 32
PID = 321


class AndroidTouchRigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        # No test can reach a system Android SDK.
        tool = self.home / "sdk/platform-tools/adb"
        tool.parent.mkdir(parents=True)
        tool.touch(mode=0o700)
        env = patch.dict(os.environ, {"ANDROID_HOME": str(self.home / "sdk"), "SIMHARBOR_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.device = d = Device()
        d.state = {
            "package": PACKAGE,
            "project": str(self.home),
            "avd": "harbor_0123456789abcdef",
            "port": 5680,
            "serverPort": 53076,
            "server": 234,
            "emulator": 235,
        }
        d.base.mkdir(mode=0o700)
        (d.base / ".owner").write_text(d.state["avd"])
        write_json(d.file, d.state)

    def test_local_opt_in_only_and_no_capability_upgrade(self):
        before = AndroidConsole(self.home)
        self.assertFalse(before.touchrig_enabled)
        self.assertFalse(any("touchrig" in key for key in android_mcp.Session(before, False).tools))
        rig.set_enabled(self.device, True)
        console = AndroidConsole(self.home)
        self.assertTrue(console.touchrig_enabled)
        with self.assertRaisesRegex(Failure, "locally"):
            before.touchrig("runtime.inspect", {})
        with self.assertRaisesRegex(Failure, "console operation"):
            console.action("runtime.reset", {})
        for operation in rig.WRITES:
            for allow in (False, 1, "yes"):
                with self.assertRaisesRegex(Failure, "write access"):
                    console.touchrig(operation, {}, allow_writes=allow)
        rig.set_enabled(self.device, False)
        with self.assertRaisesRegex(Failure, "locally"):
            console.touchrig("runtime.reset", {}, allow_writes=True)

    def test_mcp_catalog_preserves_read_only_and_declares_exact_schemas(self):
        rig.set_enabled(self.device, True)
        console = AndroidConsole(self.home)
        self.assertEqual(set(rig.INPUTS), set(rig.DESCRIPTIONS))
        for read_only in (False, True):
            session = android_mcp.Session(console, read_only)
            for op in rig.INPUTS:
                key = "android_touchrig_" + op.replace(".", "_")
                if read_only and op in rig.WRITES:
                    self.assertNotIn(key, session.tools)
                    continue
                self.assertEqual(session.tools[key]["annotations"]["readOnlyHint"], op not in rig.WRITES)
            with patch.object(console, "touchrig", return_value={"seq": 3}) as call:
                result = session.invoke("android_touchrig_stream_snapshot", {})
                self.assertEqual(result["structuredContent"], {"seq": 3})
                call.assert_called_once_with("stream.snapshot", {}, allow_writes=not read_only)

    def test_validation_before_adb_or_worker(self):
        rig.set_enabled(self.device, True)
        with patch.object(self.device, "check") as check, patch.object(rig, "_worker") as worker:
            for op, params in (
                ("disable", {}),
                ("inspect", {"kind": "network", "limit": 101}),
                ("inspect", {"kind": "storage", "path": "files/../../escape"}),
                ("inspect", {"kind": "process", "samples": 20, "intervalMs": 2000}),
                ("inspect", {"kind": "database", "path": "databases/app.db", "sql": "drop table users"}),
                ("inspect", {"kind": "push", "serial": "emulator-9999"}),
                ("stream.connect", {"serial": "phone"}),
                ("stream.status", {"token": "evil"}),
                ("stream.changes", {"after": 5}),
                ("stream.wait", {"where": {"route": "home"}, "after": 1, "processInstance": "X" * 32}),
                ("stream.wait", {"where": {"password": "x"}, "after": 1, "processInstance": INSTANCE}),
                ("runtime.perform", {"name": "safe", "args": {"unsafe": "../x"}}),
                ("runtime.perform", {"name": "safe", "requestId": "not-hex"}),
                ("runtime.mock", {"endpoint": "preset", "outcome": "remote"}),
                ("runtime.reset", {"package": "com.other"}),
                ("timeline.list", {"limit": True}),
                ("timeline.explain", {"actionId": "!" * 32}),
                ("diagnostics", {"checkpoint": True}),
                ("diagnostics", {"allowDevice": True}),
                ("diagnostics", {"pid": -1}),
            ):
                with self.subTest(op=op, params=params), self.assertRaises(Failure):
                    rig.execute(self.device, op, params, allow_writes=True)
            worker.assert_not_called()
            check.assert_not_called()

    def test_launch_disconnected_by_default_and_enrolled_only_on_opt_in(self):
        d = self.device
        self.assertTrue(
            parser().parse_args(["android", "up", "-p", ".", "--package", PACKAGE, "--touchrig"]).touchrig
        )
        for enabled in (False, True):
            rig.set_enabled(d, enabled)
            with (
                patch.object(d, "command", side_effect=[PACKAGE + "/.EditorActivity", "Status: ok"]) as adb,
                patch.object(android, "foreground", return_value=PACKAGE),
                patch.object(rig, "_worker", return_value={"connected": True}) as worker,
                patch.object(d, "check"),
            ):
                result = android.launch(d)
                self.assertEqual("stream" in result, enabled)
                self.assertEqual("apploopRuntime" in adb.call_args.args, enabled)
                self.assertEqual(worker.called, enabled)
                if enabled:
                    worker.assert_called_once_with(d, "connect", {})

    def test_release_apk_rejected_only_for_opt_in(self):
        d = self.device
        info = f"package: name='{PACKAGE}'"
        with patch.object(android_apk, "run", return_value=info) as inspect:
            android_apk.inspect(d, "app.apk", PACKAGE)
            rig.set_enabled(d, True)
            with self.assertRaises(Failure) as rejected:
                android_apk.inspect(d, "app.apk", PACKAGE)
            self.assertEqual(rejected.exception.code, "ANDROID_DEBUG_REQUIRED")
            inspect.return_value += "\napplication-debuggable"
            android_apk.inspect(d, "app.apk", PACKAGE)

    def test_lost_receipt_is_never_replayed_or_redirected_to_mailbox(self):
        d = self.device
        rig.set_enabled(d, True)
        home, folder = rig._paths(d)
        for directory in (home, folder.parent.parent, folder.parent, folder):
            directory.mkdir(mode=0o700)
        (folder / ".endpoint").touch(mode=0o600)
        request = {"requestId": "3" * 32}
        failed = Fault("SDK_NO_RECEIPT", "Operation result unknown.", 4)
        with patch.object(d, "check"), patch.object(android_stream, "rpc", side_effect=failed) as rpc:
            for code in ("SDK_NO_RECEIPT", "ANDROID_RUNTIME_UNCONFIRMED"):
                with self.assertRaises(Failure) as error:
                    rig.execute(d, "runtime.reset", request, allow_writes=True)
                self.assertEqual(error.exception.code, code)
                self.assertEqual(error.exception.details, {"written": "unknown", **request})
            rpc.assert_called_once()

    def test_refuse_stale_device_and_nonprivate_state(self):
        d = self.device
        rig.set_enabled(d, True)
        console = AndroidConsole(self.home)
        with patch.object(Device, "check") as check:
            with self.assertRaisesRegex(Failure, "Connect"):
                console.touchrig("runtime.inspect", {})
            self.assertFalse(console.touchrig("stream.status", {})["connected"])
            (d.base / "touchrig").symlink_to(self.home)
            with self.assertRaises(Failure) as error:
                console.touchrig("timeline.list", {})
            self.assertEqual(error.exception.code, "UNSAFE_STORAGE")
            write_json(d.file, {**d.state, "package": "dev.other"})
            with self.assertRaisesRegex(Failure, "instance changed"):
                console.touchrig("stream.status", {})
            self.assertEqual(check.call_count, 2)

    def test_private_transport_checks_server_ownership_before_every_command(self):
        d = self.device
        rig.set_enabled(d, True)
        run = Mock(return_value=(0, b"data"))
        transport = PrivateTransport(d, run)
        adb = str(d.paths["adb"])
        with patch.object(Device, "check") as check:
            transport([adb, "-s", d.serial, "reverse", "--list"], limit=100)
            run.assert_called_once_with([adb, "-P", "53076", "-s", d.serial, "reverse", "--list"], limit=100)
            for args in (["-s", "emulator-5554"], ["-P", "5037"], ["shell"], ["devices"]):
                with self.assertRaises(Fault):
                    transport([adb, *args])
            write_json(d.file, {**d.state, "server": 900})
            with self.assertRaises(Fault):
                transport([adb, "-s", d.serial, "shell"])
            run.assert_called_once()
            check.assert_called_once()

    def test_diagnostics_uses_the_bound_uid_and_redacts_binary_log_errors(self):
        d = self.device
        rig.set_enabled(d, True)
        request = {
            "home": str(self.home),
            "action": "diagnostics",
            "binding": list(rig.identity(d)),
            "params": {"checkpoint": True},
        }
        package_list = f"package:{PACKAGE} uid:10001\n"

        def command(argv, **kwargs):
            self.assertEqual(argv[1:3], ["-P", "53076"])
            if argv[3:] == ["devices", "-l"]:
                return 0, b"List of devices attached\nemulator-5680 device\n"
            self.assertEqual(argv[3:7], ["-s", d.serial, "shell", "-T"])
            args = argv[7:]
            if args[0] == "logcat":
                self.assertIn("--uid=1000" if "events" in args else "--uid=0,1000,10001", args)
                return 0, b"private message" if "events" in args else b""
            return 0, {
                "am": b"0",
                "cmd": package_list.encode(),
                "settings": b"42",
                "cat": b"120.00 52.10",
                "date": b"1700000120.000000000",
                "ps": f"PID UID ARGS\n321 10001 {PACKAGE}\n99 10001 com.other\n".encode(),
            }[args[0]]

        def invoke():
            with patch.object(Device, "check"), patch.object(android_wire, "command", command):
                return _dispatch(None, request)

        request["params"] = {"checkpointId": invoke()["checkpointId"]}
        result = invoke()
        self.assertEqual(result["evidenceStatus"], "unknown")
        self.assertEqual(result["missing"], ["eventsBuffer"])
        self.assertEqual(result["processes"]["pids"], [PID])
        self.assertNotIn("private message", str(result))
        package_list += "package:com.untrusted uid:10001\n"
        with self.assertRaises(Fault) as rejected:
            invoke()
        self.assertEqual(rejected.exception.code, "ANDROID_DIAGNOSTICS_UID_AMBIGUOUS")

    def test_authenticated_loopback_lifecycle_and_durable_replay(self):
        d = self.device
        rig.set_enabled(d, True)
        home, folder = rig._paths(d)
        home.mkdir(mode=0o700)
        mapping = []
        config = {}
        writes = []
        reader, writer = socket.socketpair()
        with (
            reader,
            writer,
            patch.object(Device, "check"),
            patch.object(android_wire, "command", PrivateTransport(d, lambda argv, **opts: adb(argv, opts))),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):

            def adb(argv, opts):
                self.assertEqual(argv[:5], [str(d.paths["adb"]), "-P", "53076", "-s", d.serial])
                args = argv[5:]
                if args == ["shell", "pidof", PACKAGE]:
                    return 0, str(PID).encode()
                if args[:2] == ["reverse", "--no-rebind"]:
                    mapping[:] = args[2:]
                elif args == ["reverse", "--list"]:
                    return 0, ("reverse " + " ".join(mapping)).encode()
                elif mapping and args == ["reverse", "--remove", mapping[0]]:
                    mapping.clear()
                elif args[:4] == ["shell", "-T", "run-as", PACKAGE]:
                    if "ready.json" in args[-1]:
                        return 0, json.dumps(
                            {"pid": PID, "version": 1, "stream": 1, "inspect": 1, "processInstance": INSTANCE}
                        ).encode()
                    config.update(json.load(opts["input_file"]))
                    self.assertNotIn(config["key"], " ".join(args))
                    self.assertEqual(mapping[0], "tcp:" + str(config["port"]))
                    config["app"] = executor.submit(app, int(mapping[1].split(":")[1]), config["key"])
                else:
                    self.fail("Unexpected ADB request")
                return 0, b""

            def app(port, key):
                with (
                    socket.create_connection(("127.0.0.1", port), timeout=5) as client,
                    client.makefile("rb") as src,
                ):

                    def send(**packet):
                        client.sendall(json.dumps(packet).encode() + b"\n")

                    nonce = "b" * 32
                    send(
                        type="hello",
                        version=1,
                        platform="android",
                        appId=PACKAGE,
                        pid=PID,
                        processInstance=INSTANCE,
                        nonce=nonce,
                    )
                    challenge = json.loads(src.readline())
                    transcript = f"{nonce}:{challenge['nonce']}:{INSTANCE}:{PID}:android:{PACKAGE}"

                    def proof(role):
                        return hmac.digest(key.encode(), f"{role}:{transcript}".encode(), "sha256").hex()

                    self.assertEqual(challenge["proof"], proof("host"))
                    send(type="auth", proof=proof("app"))
                    snapshot = {
                        "route": "editor",
                        "login": {"status": "unknown", "alias": None},
                        "network": {},
                        "actions": ["mute"],
                        "storage": {"muted": False, "apiKey": "private"},
                        "logs": [],
                    }
                    send(type="state", seq=1, snapshot=snapshot)
                    while True:
                        packet = json.loads(src.readline())
                        if packet["type"] == "close":
                            return
                        if packet["type"] == "inspect":
                            self.assertEqual(packet["kind"], "database")
                            self.assertEqual(packet["params"], {})
                            send(type="inspection", id=packet["id"], kind="database", result={"databases": []})
                            continue
                        if packet["action"] == "perform":
                            writes.append(packet)
                            snapshot["storage"]["muted"] = True
                            send(type="state", seq=2, snapshot=snapshot)
                        send(type="reply", id=packet["id"], ok=True, snapshot=snapshot)

            server = executor.submit(_serve, writer, home, d.serial, PACKAGE)
            reader.settimeout(5)
            with reader.makefile("rb") as source:
                self.assertTrue(json.loads(source.readline())["stream"]["connected"])
            console = AndroidConsole(self.home)
            try:
                data = console.touchrig("stream.snapshot", {})
                self.assertEqual(data["snapshot"]["storage"], {"muted": False})
                self.assertNotIn(config["key"], str(data))
                query = android_mcp.Session(console, read_only=True).invoke(
                    "android_touchrig_inspect", {"kind": "database"}
                )
                inspection = query["structuredContent"]
                self.assertEqual(set(inspection), {"databases", "expiresAt"})
                self.assertEqual(inspection["databases"], [])
                self.assertIsInstance(inspection["expiresAt"], int)
                cursor = {"after": data["seq"], "processInstance": data["processInstance"]}
                request = {"requestId": "e" * 32, "name": "mute", "args": {"value": "on"}}
                result = console.touchrig("runtime.perform", request, allow_writes=True)
                self.assertEqual(result, console.touchrig("runtime.perform", request, allow_writes=True))
                self.assertEqual(len(writes), 1)
                with self.assertRaises(Failure) as error:
                    console.touchrig("runtime.reset", {"requestId": request["requestId"]}, allow_writes=True)
                self.assertEqual(error.exception.code, "ANDROID_RUNTIME_REQUEST_CONFLICT")
                self.assertTrue(console.touchrig("runtime.inspect", {})["snapshot"]["storage"]["muted"])
                waited = console.touchrig("stream.wait", {**cursor, "where": {"storage.muted": True}})
                self.assertEqual(waited["matchSeq"], 2)
                changes = console.touchrig("stream.changes", cursor)
                self.assertEqual(changes["nextCursor"], 2)
                self.assertFalse(changes["gap"])
                stale = console.touchrig("stream.changes", {**cursor, "processInstance": "f" * 32})
                self.assertTrue(stale["gap"])
                detail = console.touchrig("timeline.explain", {"actionId": result["actionId"]})
                self.assertTrue(detail["action"]["result"]["ok"])
                self.assertNotIn("private", str(detail))
                with rig.trace(d, "tap", target="tool_split", label="secret") as event:
                    self.assertIn("actionId", event)
                tap = console.touchrig("timeline.explain", event)
                self.assertEqual(tap["action"]["args"], {"target": "tool_split"})
                self.assertNotIn("secret", str(tap))
            finally:
                android_stream._stop(folder)
            server.result(timeout=3)
            config["app"].result(timeout=3)
            self.assertFalse(mapping)
            self.assertFalse((folder / ".endpoint").exists())
            self.assertTrue(console.touchrig("timeline.list", {})["events"])
