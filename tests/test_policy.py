import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock, patch

from examples.ollama_driver import TOOLS, Policy
from simharbor import worker
from simharbor.common import encode
from simharbor.contract import OPS
from tests.base import Case


def envelope(previous=None, phase="failed"):
    return {
        "operations": list(TOOLS),
        "remainingSteps": 10,
        "previous": previous,
        "context": {
            "phase": phase,
            "last": {"failure": {"code": "ASSERTION_FAILED"}},
            "editable": ["Sources/Counter.swift"],
            "goal": "Remember the counter.",
        },
    }


class LocalPolicyTests(Case):
    def test_fake_ollama_server_exercises_local_json_response_and_revision_binding(self):
        path = "Sources/Counter.swift"
        replies = [
            {"op": "agent.read", "args": {"path": path}},
            {"op": "agent.patch", "args": {"path": path, "before": "false", "after": "true"}},
            {"op": "agent.verify", "args": {}},
        ]
        observations = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                observations.append((self.path, body))
                payload = encode({"message": {"content": encode(replies.pop(0))}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            try:
                policy = Policy("fixture", server.server_port)
                self.assertEqual(policy.choose(envelope(phase="baseline")), {"op": "agent.verify"})
                self.assertEqual(policy.choose(envelope())["op"], "agent.read")
                response = policy.choose(
                    envelope({"op": "agent.read", "data": {"path": path, "revision": "123", "text": "false"}})
                )
                self.assertEqual(response["args"]["revision"], "123")
                self.assertEqual(
                    policy.choose(envelope({"op": "agent.patch", "data": {"path": path}}, phase="edited"))["op"],
                    "agent.verify",
                )
            finally:
                server.shutdown()
                thread.join(timeout=2)
        self.assertEqual(len(observations), 3)
        self.assertEqual(observations[0][0], "/api/chat")
        self.assertFalse(observations[0][1]["stream"])
        self.assertNotIn("debug", observations[0][1]["format"]["properties"]["op"]["enum"])

    def test_outcome_unknown_never_prompts_the_model_for_a_retry(self):
        policy = Policy("fixture", 1)
        self.assertIn("stop", policy.choose(envelope(phase="blocked")))
        with self.assertRaises(ValueError):
            policy.choose(envelope({"op": "agent.patch", "error": {"written": "unknown"}}))

    def test_policy_rejects_new_commands_and_refuses_repeated_verification(self):
        policy = Policy("fixture", 1)
        with patch("examples.ollama_driver.chat", return_value={"op": "command", "args": {}}):
            self.raises("INVALID_ARGUMENT", policy.choose, envelope())
        with patch("examples.ollama_driver.chat", return_value={"op": "agent.verify", "args": {}}):
            policy.choose(envelope())
            self.assertIn("stop", policy.choose(envelope()))

    def test_local_lldb_inspection_requires_same_stop_and_target(self):
        self.assertNotIn("inspect", OPS)
        broker = worker.Broker("alpha", self.state["id"])
        request = {"instance": broker.identity, "kind": "local", "command": "frame info", "stopId": "older"}
        self.raises("DEBUGGER_NOT_STOPPED", broker.handle, request)
        debugger = broker.debugger = Mock(pid=912)
        debugger.status.return_value = {"state": "stopped", "stopId": "current"}
        self.raises("STALE_STOP", broker.handle, request)
        with patch("simharbor.worker.target", return_value=(912, "executable")):
            broker.handle({**request, "stopId": "current"})
        debugger.local_command.assert_called_once_with("frame info")
        debugger.local_expression.assert_not_called()
