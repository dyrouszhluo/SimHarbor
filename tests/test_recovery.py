import contextlib
import io
import json
import os
from unittest.mock import patch

from simharbor import assignment, cli, driver, history, host, learning, mcp
from simharbor.xcui import XCTest
from tests.base import Case, task


class RecoveryTests(Case):
    def setUp(self):
        super().setUp()
        assignment.assign(self.state, task())

    def test_recovery_does_not_repeat_or_infer_success(self):
        current = assignment.read_task(self.state)
        current["phase"] = "verifying"
        current["inFlight"] = {"started": current["started"], "id": "123"}
        assignment.persist(self.state, current)
        session = host.bound("alpha", edit=True)
        with patch("simharbor.flows.run_flow") as run_flow:
            summary = host.recover(session)
            run_flow.assert_not_called()
        self.assertEqual(summary["phase"], "blocked")
        self.assertEqual(summary["last"]["failure"]["written"], "unknown")
        self.assertEqual(summary["last"]["attemptId"], "123")
        self.assertEqual(summary["remaining"], 2)
        self.assertEqual(learning.summarize()[0]["fixed"], 0)
        self.raises("NO_INTERRUPTED_ATTEMPT", host.recover, session)

    def test_generating_mcp_config_pins_the_assignment_on_restart(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(["connect", "alpha", "--edit"]), 0)
        config = json.loads(output.getvalue())["mcpServers"]["simharbor-alpha"]
        args = config["args"]
        with patch.object(mcp, "serve") as serve:
            serve.return_value = 0
            self.assertEqual(cli.main(args), 0)
            serve.assert_called_once()
        assignment.assign(self.state, task(name="different"))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(args), 3)
        self.assertEqual(json.loads(output.getvalue())["error"]["code"], "TASK_CHANGED")

    def test_history_preserves_assertion_failure_and_structured_replay(self):
        def failing():
            return {"phase": "failed", "last": {"failure": {"code": "ASSERTION_FAILED"}}}

        first = history.execute(self.state, "agent.verify", {}, "check", failing)
        replay = history.execute(self.state, "agent.verify", {}, "check", self.fail)
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(history.events(self.state)["events"][0]["outcome"], "ASSERTION_FAILED")

    def test_full_pipe_times_out(self):
        read, write = os.pipe()
        self.addCleanup(os.close, read)
        with os.fdopen(write, "wb") as stream:
            self.raises("DRIVER_TIMEOUT", driver.deliver, stream, {"payload": "a" * 1048576}, 0.02)

    def test_user_interface_environment_problems_are_not_regressions(self):
        with patch.object(XCTest, "__init__", return_value=None):
            bridge = XCTest(self.state)
        bridge.pending = False
        from unittest.mock import Mock

        bridge.channel = Mock()
        for code, status in [
            ("APP_NOT_FOREGROUND", 3),
            ("UI_UNAVAILABLE", 3),
            ("UI_ACTION_UNCONFIRMED", 4),
            ("ELEMENT_NOT_FOUND", 1),
        ]:
            bridge.pending = False
            with patch.object(bridge, "_receive", return_value={"ok": False, "code": code}):
                failure = self.raises(code, bridge.execute, {"action": "tap"}, None)
            self.assertEqual(failure.exit_code, status)
            self.assertEqual(failure.details["written"], "unknown" if status == 4 else "none")
