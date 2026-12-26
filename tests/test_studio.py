import contextlib
import http.client
import json
import threading
from pathlib import Path
from unittest.mock import Mock, patch

from simharbor import api, codex_cli, gateway, host
from simharbor.common import encode, parse_json
from simharbor.errors import Failure
from simharbor.local_console import LocalConsole
from simharbor.session import FULL, Session
from tests.base import Case


def reply(plan):
    return "\n".join(
        encode(obj)
        for obj in (
            {"type": "thread.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": encode(plan)}},
            {"type": "turn.completed"},
        )
    )


class CliTests(Case):
    def setUp(self):
        super().setUp()
        which = patch.object(codex_cli.shutil, "which", return_value="/usr/bin/codex")
        self.which = which.start()
        self.addCleanup(which.stop)

    def test_single_scoped_host_operation(self):
        session = Mock()
        session.call.return_value = {"phase": "failed"}
        user = "请验收。'$(x)'"
        with patch.object(codex_cli, "run", return_value=reply({"op": "verify"})) as run:
            response = codex_cli.execute(session, user, "one-shot")
        session.call.assert_called_once_with("agent.verify", {}, "one-shot")
        self.assertEqual(response["result"]["phase"], "failed")
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ["codex", "exec"])
        self.assertEqual(argv[argv.index("--model") + 1], "gpt-6.3-astra")
        self.assertNotIn(user, argv)
        for opt in (
            "--ephemeral",
            "--ignore-user-config",
            "--no-subagents",
            "--sandbox",
            "read-only",
            "--output-schema",
        ):
            self.assertIn(opt, argv)
        self.assertNotIn("--trust", argv)
        self.assertIn(user, run.call_args.kwargs["stdin"].decode())
        self.assertFalse(Path(run.call_args.kwargs["cwd"]).exists())

    def test_model_cannot_issue_other_commands_or_arguments(self):
        session = Mock()
        with patch.object(codex_cli, "run") as run:
            for response in (
                reply({"op": "rm"}),
                reply({"op": "run", "args": {"path": "/etc"}}),
                reply({"op": "run"}) + "\n" + reply({"op": "run"}),
                reply({"op": "run"}).splitlines()[1],
                reply("op"),
            ):
                run.return_value = response
                self.raises("CLI_OUTPUT", codex_cli.execute, session, "ignored")
            run.return_value = reply({"op": "unsupported"})
            self.raises("UNSUPPORTED_REQUEST", codex_cli.execute, session, "delete app")
            run.return_value = None
            self.raises("CLI_UNAVAILABLE", codex_cli.plan, "test")
            self.which.return_value = None
            self.raises("CLI_MISSING", codex_cli.plan, "run")
            self.raises("INVALID_ARGUMENT", codex_cli.plan, "   ")
            self.raises("INVALID_ARGUMENT", codex_cli.plan, "a" * 601)
        session.call.assert_not_called()

    def test_no_persistent_or_remote_opt_in(self):
        self.raises("INVALID_ARGUMENT", LocalConsole, host.bound("alpha", device_only=True), codex=True)
        default = LocalConsole(Session("alpha"))
        with patch.object(codex_cli, "plan") as plan:
            self.raises(
                "UNAVAILABLE", default.call, {"op": "codex.plan", "args": {"platform": "ios", "text": "run"}}
            )
            plan.assert_not_called()
        self.raises("INVALID_ARGUMENT", gateway.serve, Session("alpha"), 7411, True, local=default)
        self.raises("INVALID_ARGUMENT", LocalConsole, Session("alpha"), movie="../clip.mp4")

    def test_model_output_is_only_a_preview_in_browser(self):
        session = Mock(scopes=FULL)
        local = LocalConsole(session, codex=True)
        action = {"op": "codex.plan", "args": {"platform": "ios", "text": "test"}}
        with patch.object(codex_cli, "run", return_value=reply({"op": "test"})):
            self.assertEqual(local.call(action)["op"], "test")
        session.call.assert_not_called()
        self.raises("INVALID_ARGUMENT", local.call, {**action, "shell": "echo 1"})
        with local._planner:
            self.raises("BUSY", local.call, action)
        session.state.side_effect = Failure("TASK_CHANGED", "reconnect", 3)
        self.raises("TASK_CHANGED", local.call, action)


class LocalToolsTests(Case):
    def setUp(self):
        super().setUp()
        self.local = LocalConsole(Session("alpha"), movie="demo.mp4")
        self.local.android = Mock(home=self.root)
        self.local.android.action.return_value = {"task": "test", "apk": "/private/apk", "log": "/private/log"}
        self.local.android.screen.return_value = b"\x89PNG\r\n\x1a\npreview"
        self.server = api.Server(("127.0.0.1", 0), "test", Mock(), local=self.local)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.015}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, auth=True):
        with contextlib.closing(
            http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        ) as channel:
            headers = {"Content-Type": "application/json"}
            if auth:
                headers["Authorization"] = "Bearer test"
            channel.request("POST" if body else "GET", path, encode(body) if body else None, headers)
            result = channel.getresponse()
            return result.status, result.read()

    def test_private_native_routes(self):
        for path in ("/local/features", "/local/android.png", "/local/android.mp4", "/local/ios.mp4"):
            self.assertEqual(self.request(path, auth=False)[0], 401)
        self.assertEqual(self.request("/local/other.mp4")[0], 404)
        self.assertEqual(self.request("/local/android.png"), (200, b"\x89PNG\r\n\x1a\npreview"))
        payload = {"op": "android.run", "args": {}}
        status, body = self.request("/local/action", payload)
        self.assertEqual(status, 200)
        self.assertEqual(parse_json(body)["data"], {"task": "test"})
        self.assertEqual(self.request("/local/action", {"op": "android.down", "args": {}})[0], 400)
        self.assertEqual(
            self.request("/local/action", {"op": "android.pull", "args": {"path": "/private"}})[0], 400
        )
        self.assertEqual(self.request("/local/action", payload, auth=False)[0], 401)
        self.local.android.action.assert_called_once_with("run", {})
        self.server.peer.assert_not_called()
        self.server.local = None
        self.assertEqual(json.loads(self.request("/local/features")[1])["data"], {})
        self.assertEqual(self.request("/local/action", payload)[0], 409)

    def test_bound_movie_must_be_regular_and_host_selected(self):
        folder = self.root / "android" / "artifacts"
        folder.mkdir(parents=True)
        movie = folder / "private.mp4"
        valid = b"\0\0\0\x14ftypisom"
        movie.write_bytes(valid)
        self.local.android.action.return_value = {"path": str(movie), "sha256": "abc"}
        self.assertEqual(self.request("/local/android.mp4"), (200, valid))
        self.assertFalse(movie.exists())
        outside = self.root / "not-mine.mp4"
        outside.write_bytes(valid)
        self.local.android.action.return_value = {"path": str(outside)}
        self.assertEqual(self.request("/local/android.mp4")[0], 400)
        self.assertTrue(outside.exists())
        with patch(
            "simharbor.delivery.pull",
            side_effect=lambda session, name, file, limit: file.write_bytes(valid) and {"sha256": "abc"},
        ) as pull:
            self.assertEqual(self.request("/local/ios.mp4"), (200, valid))
            self.assertEqual(pull.call_args.args[1], "demo.mp4")
            data = {"op": "movie.inspect", "args": {"platform": "ios", "sha256": "old"}}
            with patch("simharbor.media_check.check", return_value={"passed": True}) as check:
                self.assertEqual(self.request("/local/action", data)[0], 409)
                check.assert_not_called()
                data["args"]["sha256"] = "abc"
                self.assertEqual(self.request("/local/action", data)[0], 200)
                check.assert_called_once()
        self.assertEqual(self.request("/local/ios.mp4?file=other")[0], 404)
