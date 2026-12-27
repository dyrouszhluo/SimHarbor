import hashlib
import json
import socket
import uuid
from argparse import Namespace
from unittest.mock import Mock, patch

from simharbor import lab, lab_verify
from simharbor.common import write_json
from tests.base import Case


class DockerLab(Case):
    def setUp(self):
        super().setUp()
        self.run_state = {
            "pid": 999998,
            "start": "private launch",
            "port": 7418,
            "profile": "xcode",
            "iosOnly": False,
            "root": str(lab.ROOT),
            "run": uuid.uuid4().hex,
        }
        write_json(lab.directory() / "state.json", self.run_state)
        self.file = lab.link(self.run_state)
        self.file.write_text("http://127.0.0.1:7418/#demo-token\n")
        self.file.chmod(0o600)

    def test_status_probe_does_not_leak_token_or_kill_a_recycled_pid(self):
        with patch.object(lab, "process", return_value="other launch"), patch.object(lab.os, "kill") as kill:
            self.assertEqual(lab.probe(self.run_state), {"phase": "stopped"})
            lab.stop(self.run_state, True)
            kill.assert_not_called()
        self.assertFalse(self.file.exists())
        self.assertIsNone(lab.config())

    def test_lab_configuration_is_pinned_to_a_private_launch(self):
        ok = b'{"ok":true,"data":{"lab":true,"android":true,"acceptance":true}}'
        with (
            patch.object(lab, "process", return_value=self.run_state["start"]),
            patch.object(lab.Client, "_request", return_value=ok),
        ):
            result = lab.probe(self.run_state)
            self.assertEqual(result["phase"], "ready")
            connect = lab.run(Namespace(action="connect"))
            self.assertNotIn("demo-token", json.dumps([result, connect]))
            self.assertEqual(
                connect["mcpServers"]["simharbor"]["args"], ["client-mcp", "--url-file", str(self.file)]
            )
            self.assertEqual(lab.launch(Namespace(port=7418, profile="xcode", ios_only=False)), self.run_state)
            self.raises("INVALID_ARGUMENT", lab.launch, Namespace(port=7411, profile="xcode", ios_only=False))

    def test_harmony_pairing_is_explicit_pinned_and_probed_without_exposing_an_identifier(self):
        args = Namespace(port=7418, profile="xcode", ios_only=False, harmony_target="device-987")
        self.raises("INVALID_ARGUMENT", lab.launch, args)
        args.harmony_bundle = "dev.simharbor.motionlab"
        with patch.object(lab, "process", return_value=self.run_state["start"]):
            self.raises("INVALID_ARGUMENT", lab.launch, args)
            state = {**self.run_state, "harmony": lab.watch_binding(args)}
            write_json(lab.directory() / "state.json", state)
            self.assertEqual(lab.launch(args), state)
            self.raises("INVALID_ARGUMENT", lab.launch, Namespace(port=7418, profile="xcode", ios_only=False))
            args.harmony_target = "other"
            self.raises("INVALID_ARGUMENT", lab.launch, args)
            features = {"lab": True, "android": True, "acceptance": False}
            with patch.object(lab.Client, "_request") as request:
                request.return_value = json.dumps({"data": features}).encode()
                self.assertEqual(lab.probe(state)["phase"], "unreachable")
                features["harmony"] = True
                request.return_value = json.dumps({"data": features}).encode()
                result = lab.probe(state)
                self.assertTrue(result["harmony"])
                self.assertNotIn("device-987", json.dumps(result))
        args.harmony_target = "any"
        self.raises("INVALID_ARGUMENT", lab.launch, args)

    def test_busy_port_is_reported_before_any_device_or_worktree_is_created(self):
        with (
            socket.create_server(("127.0.0.1", 0)) as busy,
            patch.object(lab, "process", return_value=None),
            patch.object(lab.subprocess, "Popen") as spawn,
            patch.object(lab.lab_snapshot, "pin", return_value={"name": "edits"}),
            patch.object(lab.lab_snapshot, "prepare") as prepare,
        ):
            args = Namespace(port=busy.getsockname()[1], profile="xcode", ios_only=False, workspace="edits")
            self.raises("PORT_UNAVAILABLE", lab.launch, args)
            spawn.assert_not_called()
            prepare.assert_not_called()

    def test_startup_timeout_is_not_a_ready_result(self):
        args = Namespace(action="up", port=7418, wait=-1)
        self.raises("INVALID_ARGUMENT", lab.run, args)
        with (
            patch.object(lab, "launch", return_value=self.run_state),
            patch.object(lab, "probe", return_value={"phase": "starting"}),
            patch.object(lab.time, "monotonic", side_effect=[0, 3, 5]),
            patch("sys.stderr"),
        ):
            args.wait = 2
            self.raises("LAB_TIMEOUT", lab.run, args)
            args.wait = 0
            self.assertEqual(lab.run(args), {"phase": "starting"})

    def test_inspections_check_shapes_without_retaining_private_data(self):
        client = Mock()
        replies = [
            {"memory": {}},
            {"size": [402, 874]},
            {"files": ["private"]},
            {"databases": []},
            {"enabled": False},
            {"received": []},
        ]
        for platform in ("ios", "android"):
            client.call.side_effect = replies
            result = lab_verify.check_inspection(client, platform)
            self.assertEqual(len(result), 6)
            self.assertNotIn("private", json.dumps(result))
            self.assertEqual(
                client.call.call_args.args[0], ("android." if platform == "android" else "") + "touchrig.inspect"
            )
        client.call.side_effect = [{"memory": None}]
        self.raises("INSPECTION_MISSING", lab_verify.check_inspection, client, "android")

    def test_no_vacuous_success_after_an_export_timeout(self):
        client = Mock()
        client._request.return_value = {"phase": "failed", "platforms": {"ios": {"error": "ASSERTION_FAILED"}}}
        self.assertEqual(lab_verify.verify(client, android=False)["phase"], "failed")
        client.call.assert_not_called()
        self.raises("INVALID_ARGUMENT", lab_verify.verify, client, android=False, transfer=True)

    def test_transfer_requires_fresh_stream_matching_digests_and_replay(self):
        movie = b"\x00\x00\x00 ftyp" + bytes(3000)
        sha = hashlib.sha256(movie).hexdigest()
        receipt = set()
        client = Mock()
        corrupt = False
        stale = False

        def request(method, path, body=None, stream=None):
            if method == "GET":
                return stream.write(movie + (b"x" if corrupt else b""))
            message = json.loads(body)
            if message["op"] == "acceptance.run":
                return {
                    "phase": "verified",
                    "platforms": {
                        p: {"phase": "verified", "passed": True, "sha256": sha} for p in ("ios", "android")
                    },
                }
            self.assertEqual(message["op"], "movie.transfer")
            source = message["args"]["platform"]
            self.assertEqual(message["args"]["sha256"], sha)
            replay = source in receipt
            receipt.add(source)
            return {"destination": "android" if source == "ios" else "ios", "replayed": replay}

        def call(op, *args):
            fields = (
                {"clips": 2, "filter": "Mono"}
                if op.startswith("android.")
                else {"parts": 2, "mono": 1, "speedPercent": 200, "square": 1, "exports": 1}
            )
            return {
                "connected": True,
                "gap": stale,
                "freshness": "fresh",
                "seq": 17,
                "snapshot": {"storage": {"durationMs": 3750, **fields}},
            }

        client._request.side_effect = request
        client.call.side_effect = call
        corrupt = True
        self.assertEqual(lab_verify.verify(client, android=True, transfer=True)["error"], "DOCUMENT_CHANGED")
        corrupt = False
        stale = True
        self.assertEqual(lab_verify.verify(client, android=True, transfer=True)["phase"], "blocked")
        self.assertFalse(receipt)
        stale = False
        prepare = Mock(side_effect=lambda: self.assertEqual(receipt, {"ios"}))
        lab_verify.verify(client, android=True, transfer=False, before_ios_import=prepare)
        prepare.assert_not_called()
        report = lab_verify.verify(client, android=True, transfer=True, before_ios_import=prepare)
        prepare.assert_called_once_with()
        self.assertEqual(report["phase"], "verified")
        self.assertEqual(receipt, {"ios", "android"})
        self.assertTrue(report["platforms"]["ios"]["transfer"]["replayVerified"])
