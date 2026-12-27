import http.client
import io
import json
import threading
from unittest.mock import Mock, patch

from simharbor import api, client, contract, driver, interactions, mcp, worker
from simharbor.common import encode
from simharbor.errors import Failure
from simharbor.session import FULL, Session
from simharbor.touchrig.debugger import _variable, validate
from simharbor.touchrig.runtime_contract import validate_params
from tests.base import Case


class ProtocolTests(Case):
    def test_catalog_matches_all_public_operations(self):
        catalog = contract.catalog()
        self.assertEqual(catalog["protocol"], "simharbor/v1")
        self.assertEqual(set(catalog["operations"]), set(contract.OPS))
        for op in catalog["operations"].values():
            self.assertIn(op["scope"], FULL)
            self.assertFalse(op["inputSchema"]["additionalProperties"])
        for name in ("shell", "lldb", "agent.pass", "rm", "app.exec", "debug.eval", "reset"):
            self.assertNotIn(name, contract.OPS)

    def test_invalid_inputs_never_reach_simulator(self):
        bad = [
            ("ui.type", {"text": "x", "target": "search", "extra": True}),
            ("ui.point", {"x": -0.1, "y": 0.5}),
            ("ui.point", {"x": 0, "y": True}),
            ("ui.drag", {"x": 0, "y": 0, "endX": 0}),
            ("app.url", {"url": "bad\x00url"}),
            ("test", {"args": ["any"]}),
            ("record", {"seconds": 90}),
            ("agent.patch", {"path": "xx"}),
            ("flow", {"steps": []}),
        ]
        with patch("simharbor.devices.verify") as check:
            for name, params in bad:
                self.raises("INVALID_ARGUMENT", Session("alpha").call, name, params)
            check.assert_not_called()

    def test_debugger_stop_token_and_control_arguments(self):
        self.raises("INVALID_ARGUMENTS", validate, "continue", {})
        self.raises("INVALID_ARGUMENT", validate, "continue", {"stopId": "old"})
        self.raises("INVALID_ARGUMENT", validate, "attach", {"breakpoints": [{"path": "../private", "line": 1}]})
        self.raises("INVALID_ARGUMENT", validate, "attach", {"breakpoints": [{"symbol": "foo\nexpr bar"}]})
        self.raises("UNKNOWN_DEBUGGER_OPERATION", worker.debug, self.state, "evaluate", {"expression": "42"})
        self.assertEqual(validate("next", {"stopId": "a" * 32}), {"stopId": "a" * 32})
        self.assertEqual(_variable({"name": "flag", "type": "Swift.Bool", "value": "true"})["value"], True)
        for item in (
            {"name": "authToken", "type": "Int", "value": "8"},
            {"name": "content", "type": "String", "value": "secret"},
        ):
            self.assertEqual(_variable(item)["value"], "<redacted>")

    def test_runtime_selectors_and_type_safe_comparisons(self):
        snapshot = {"storage": {"a.b": 0}, "network": {"url.view": {"hits": 2, "misses": 0}}}
        self.assertEqual(interactions.read_path(snapshot, "network.url.view.hits"), 2)
        self.assertEqual(interactions.read_path(snapshot, "storage.a.b"), 0)
        self.raises("UNKNOWN_FIELD", interactions.read_path, snapshot, "__dict__")
        with patch("simharbor.runtime.sdk", return_value=snapshot):
            err = self.raises(
                "ASSERTION_FAILED",
                interactions.wait_for,
                self.state,
                "runtime.wait",
                {"where": {"storage.a.b": False}, "timeoutMs": 0},
            )
        self.assertEqual(err.exit_code, 1)

    def test_runtime_wait_shares_remaining_deadline_with_resume_handshake(self):
        # The first heartbeat takes six seconds after a breakpoint. The next
        # observation gets the balance of the same budget, not another 15 s.
        times = [100.0, 100.0, 106.0, 106.15]
        replies = [{"storage": {"parts": n}} for n in (1, 2)]
        with (
            patch("simharbor.interactions.time.monotonic", side_effect=times),
            patch("simharbor.interactions.time.sleep"),
            patch("simharbor.runtime.sdk", side_effect=replies) as read,
        ):
            ack = interactions.wait_for(
                self.state, "runtime.wait", {"where": {"storage.parts": 2}, "timeoutMs": 15000}
            )
        self.assertTrue(ack["matched"])
        self.assertEqual(read.call_args_list[0].kwargs["timeout"], 15)
        self.assertAlmostEqual(read.call_args_list[1].kwargs["timeout"], 8.85)

    def test_cannot_use_incomplete_tree_to_prove_absence(self):
        with patch("simharbor.interactions.tree", return_value={"nodes": [], "truncated": True}):
            self.raises(
                "INCOMPLETE_TREE", interactions.wait_for, self.state, "ui.wait", {"target": "A", "gone": True}
            )

    def test_virtual_ble_and_business_actions_are_finite(self):
        self.raises(
            "INVALID_ARGUMENT", validate_params, "gatt", "write", {"characteristic": "FFF1", "value": 256}
        )
        self.raises("INVALID_ARGUMENT", validate_params, "runtime", "mock", {"endpoint": "x", "outcome": "send"})
        self.raises("INVALID_ARGUMENT", validate_params, "runtime", "perform", {"name": "password"})
        params = {"characteristic": "2A37", "value": 76}
        self.assertEqual(validate_params("gatt", "notify", params), params)

    def test_driver_cannot_forge_a_verdict_or_submit_a_command(self):
        for value in (
            {"status": "verified"},
            {"op": "shell", "args": {"cmd": "echo"}},
            {"op": "agent.verify", "result": "pass"},
            {"op": "run"},
            {"op": "rm"},
        ):
            with (self.root / "reply").open("w+b") as file:
                file.write((encode(value) + "\n").encode())
                file.seek(0)
                self.raises("INVALID_ARGUMENT", driver.decision, file, 1)

    def test_driver_multiple_decisions_fail_closed(self):
        with (self.root / "reply").open("w+b") as file:
            file.write(b'{"op":"agent.verify"}\n{"op":"agent.verify"}\n')
            file.seek(0)
            self.raises("INVALID_ARGUMENT", driver.decision, file, 1)


class MCPTests(Case):
    def test_initialization_and_line_protocol(self):
        parts = [
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/list"},
            {"id": "abc", "method": "ping"},
            {"id": 4, "method": "doesNotExist"},
        ]
        data = "parse error\n" + "\n".join(encode({"jsonrpc": "2.0", **row}) for row in parts) + "\n"
        out = io.StringIO()
        mcp.serve(Session("alpha", {"device"}), io.BytesIO(data.encode()), out)
        replies = list(map(json.loads, out.getvalue().splitlines()))
        self.assertEqual(len(replies), 5)
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1]["result"]["protocolVersion"], "2025-06-18")
        names = {item["name"] for item in replies[2]["result"]["tools"]}
        self.assertEqual(names, {"harbor_observe", "harbor_discover", "harbor_call"})
        self.assertEqual(replies[3]["id"], "abc")
        self.assertEqual(replies[4]["error"]["code"], -32601)

    def test_discovery_and_typed_validation(self):
        session = Session("alpha")
        info = mcp.invoke(session, "harbor_discover", {"op": "ui.tap"})
        self.assertIn("target", info["structuredContent"]["args"]["properties"])
        result = mcp.respond(
            session,
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "tools/call",
                "params": {"name": "harbor_call", "arguments": {"op": "shell"}},
            },
        )
        self.assertTrue(result["result"]["isError"])
        self.assertEqual(result["result"]["structuredContent"]["error"]["code"], "INVALID_ARGUMENT")

    def test_observe_and_failed_verdict(self):
        session = Mock(scopes=FULL)
        session.frame.return_value = b"image"
        session.call.return_value = {"nodes": []}
        result = mcp.invoke(session, "harbor_observe", {"image": True})
        self.assertEqual(result["content"][1]["mimeType"], "image/jpeg")
        session.call.return_value = {"phase": "failed", "last": {"status": "failed"}}
        result = mcp.invoke(session, "harbor_verify", {"requestId": "check"})
        self.assertTrue(result["isError"])
        session.call.assert_called_with("agent.verify", {}, "check")


class GatewayTests(Case):
    def setUp(self):
        super().setUp()
        self.session = Mock(name="s", scopes=FULL)
        self.session.frame.return_value = b"\xff\xd8image"
        self.session.call.return_value = {"platform": "ios"}
        self.server = api.Server(("127.0.0.1", 0), "secret", lambda r: api.execute(self.session, r))
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.015}, daemon=True
        )
        self.thread.start()
        self.addCleanup(self.shutdown)
        self.base = "http://127.0.0.1:" + str(self.server.server_port)
        self.client = client.Client(self.base + "#secret", timeout=2)

    def shutdown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        try:
            c.request(method, path, body=body, headers=headers)
            res = c.getresponse()
            return res.status, res.headers, res.read()
        finally:
            c.close()

    def test_only_static_assets_are_public(self):
        for path in api.STATIC:
            status, headers, _ = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.request("GET", "/v1/frame.jpg")[0], 401)
        self.assertEqual(self.request("POST", "/v1/call", b"{}")[0], 401)
        self.assertEqual(self.request("GET", "/", Host="attacker.test")[0], 403)
        self.assertEqual(
            self.request("GET", "/v1/frame.jpg", Authorization="Bearer secret", Origin="null")[0], 403
        )
        self.session.frame.assert_not_called()
        self.session.call.assert_not_called()

    def test_authenticated_local_calls_and_sdk(self):
        self.assertEqual(self.client.call("describe"), {"platform": "ios"})
        self.session.call.assert_called_once_with("describe", {}, None)
        self.assertEqual(self.client.frame(), b"\xff\xd8image")
        self.session.call.side_effect = Failure("MISSING", "Unavailable", 3, requestId="x")
        self.assertEqual(self.raises("MISSING", self.client.call, "status").details["requestId"], "x")

    def test_movie_stream_is_authenticated_chunked_and_scoped(self):
        from simharbor.common import mkdir
        from simharbor.devices import path_for

        self.session.state.return_value = self.state
        filename = "f" * 32 + ".mp4"
        path = "/v1/video/" + filename
        root = mkdir(path_for("alpha") / "captures")
        target = root / filename
        data = b"\0\0\0 ftypisom" + b"\x01" * (api.CHUNK * 2 + 76)
        target.write_bytes(data)
        auth = {"Authorization": "Bearer secret"}
        self.assertEqual(self.request("GET", path)[0], 401)
        status, headers, response = self.request("GET", path, **auth)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "video/mp4")
        self.assertEqual(data, response)
        stream = io.BytesIO()
        self.assertEqual(self.client.evidence(path, stream), len(data))
        self.assertEqual(stream.getvalue(), data)
        self.raises("INVALID_ARGUMENT", self.client.evidence, "http://example.com/file.mp4")
        target.rename(self.root / "hidden.mp4")
        target.symlink_to(self.root / "hidden.mp4")
        self.assertEqual(self.request("GET", path, **auth)[0], 404)
        self.assertFalse(api.execute(self.session, {"video": "/elsewhere", "offset": 0})["ok"])

    def test_ui_search_is_bounded_and_does_not_trigger_the_result(self):
        missing = Failure("ELEMENT_NOT_FOUND", "No result", 1, written="none")
        with patch("simharbor.interactions.rpc", side_effect=[missing, {}, {"ok": True}]) as command:
            found = interactions.scroll_to(self.state, {"target": "card"})
            self.assertEqual(found["swipes"], 1)
            self.assertEqual(
                [x.kwargs["command"]["action"] for x in command.call_args_list], ["check", "swipe", "check"]
            )
        with patch("simharbor.interactions.rpc", side_effect=[missing, {}, missing]) as command:
            failure = self.raises(
                "ELEMENT_NOT_FOUND", interactions.scroll_to, self.state, {"target": "card", "maxSwipes": 1}
            )
            self.assertEqual(failure.details["written"], "partial")
            self.assertEqual(command.call_count, 3)
        with patch(
            "simharbor.interactions.rpc", side_effect=Failure("AMBIGUOUS_ELEMENT", "Ambiguous", 1)
        ) as command:
            self.raises("AMBIGUOUS_ELEMENT", interactions.scroll_to, self.state, {"label": "card"})
            command.assert_called_once()

    def test_sdk_refuses_tokens_on_nonlocal_urls(self):
        for base in (
            "http://127.0.0.1:123456",
            "http://127.0.0.1:x/",
            "http://example.com:4444",
            "https://user@127.0.0.1:80",
            "http://127.0.0.1.example.org:80",
            "http://127.0.0.1:4000/evil",
            "http://user@127.0.0.1:9999",
        ):
            self.raises("INVALID_ARGUMENT", client.Client, base, "secret")

    def test_path_traversal_and_unexpected_fields(self):
        headers = {"Authorization": "Bearer secret", "Content-Type": "application/json"}
        for candidate in ("/v1/proof/1/1-../../illegal", "/v1/capture/%2e%2e", "/v1/review/.", "/../api.py"):
            self.assertEqual(self.request("GET", candidate, **headers)[0], 404)
        for data in ('{"op":"x","op":"y"}', "null", '{"op":"run","workspace":"/"}', '{"op":"status","args":1}'):
            self.assertEqual(self.request("POST", "/v1/call", data, **headers)[0], 400)
        self.session.call.assert_not_called()

    def test_session_scope_checked_again_on_mac(self):
        handle = Session("alpha", {"device"})
        for req in (
            {"op": "rm"},
            {"op": "agent.patch"},
            {"op": "run"},
            {"op": "debug"},
            {"resource": "/etc/passwd"},
        ):
            reply = api.execute(handle, req)
            self.assertFalse(reply["ok"])
            self.assertIn(reply["error"]["code"], ("UNAVAILABLE", "NOT_FOUND"))
