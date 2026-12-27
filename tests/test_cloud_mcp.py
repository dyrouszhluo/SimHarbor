import io
from types import SimpleNamespace
from unittest.mock import patch

from simharbor import cloud_access as access
from simharbor import cloud_inspect, cloud_mcp, cloud_queue, cloud_server, workspace_store
from simharbor.cloud_client import Client
from simharbor.cloud_dispatch import dispatch
from simharbor.common import encode, parse_json
from tests.base import Case


class OfflineClient(Client):
    """Use the real RPC dispatcher and per-call authentication without a socket."""

    def __init__(self, token):
        super().__init__({"url": "https://offline.invalid", "token": token, "role": "agent"})
        self.sent = []

    def request(self, path, body, *, binary=False):
        if path != "/v1/rpc":
            raise AssertionError(path)
        request = parse_json(body)
        self.sent.append(request)
        return dispatch(access.authenticate(self.profile["token"]), request)


class CloudMCPTests(Case):
    def setUp(self):
        super().setUp()
        self.owner = access.token()
        cloud_server.initialize(self.owner)
        source = self.root / "project"
        source.mkdir()
        (source / "view.swift").write_text("let value = 1")
        (source / "guide").write_text("readonly")
        (source / "private").write_text("hidden")
        self.base = workspace_store.initialize("team", source)["revision"]
        self.grant = access.agent("team", "editor", ["guide"], ["view.swift", "new"], check=True)
        self.client = OfflineClient(self.grant["token"])
        self.session = cloud_mcp.Session(self.client)
        self.submit = {
            "at": self.base,
            "requestId": "check-1",
            "checks": [{"path": "view.swift", "contains": "2"}],
        }

    def invoke(self, name, **args):
        return self.session.invoke(name, args)["structuredContent"]

    def test_profile_claims_cannot_open_a_privileged_session(self):
        worker = access.worker("linux", ["inspect"])
        for token in (self.owner, worker["token"]):
            client = OfflineClient(token)
            self.raises("ACCESS_DENIED", cloud_mcp.serve, client)
            self.assertEqual(client.sent, [{"op": "auth.me", "args": {}}])
        access.revoke(self.grant["grantId"])
        self.raises("AUTH_FAILED", self.session.invoke, "workspace_status", {})

    def test_explicit_native_feedback_is_read_only_and_limited_to_one_branch_and_receipt(self):
        task = cloud_queue.submit("team", self.base, {"kind": "ios", "touchrig": True}, "launch")
        key = task["jobId"]

        def share(name, job_id):
            return access.agent(name, "reviewer", ["guide"], [], evidence=[job_id])

        self.raises("INVALID_ARGUMENT", share, "team", key)
        job = cloud_queue.claim("mac", ["ios"])["job"]
        image = b"\x89PNG\r\n\x1a\n"
        state = {"route": "editor", "storage": {"durationMs": 6400}}
        raw = {
            "phase": "completed",
            "launched": True,
            "released": True,
            "log": "private",
            "touchrig": {"fresh": True, "fields": ["durationMs"], "seq": 1},
        }
        cloud_queue.finish(
            "mac", key, job["lease"], raw, {"screen.png": image, "touchrig.json": encode(state).encode()}
        )
        workspace_store.Workspace("team").fork("fork", self.base)
        self.raises("INVALID_ARGUMENT", share, "fork", key)
        self.raises("ACCESS_DENIED", self.client.call, "job.result", jobId=key)
        grant = share("team", key)
        reviewer = OfflineClient(grant["token"])
        session = cloud_mcp.Session(reviewer)
        self.assertEqual(session.invoke("workspace_status", {})["structuredContent"]["evidence"], [key])
        self.assertNotIn("job_submit", session.tools)
        self.assertNotIn("workspace_write", session.tools)
        self.assertTrue(session.tools["workspace_evidence"]["annotations"]["readOnlyHint"])
        result = session.invoke("workspace_evidence", {"jobId": key, "key": "screen.png"})
        self.assertEqual(result["content"][1]["type"], "image")
        self.assertNotIn("private", encode(result))
        self.assertNotIn("private", encode(reviewer.call("job.result", jobId=key)))
        self.assertTrue(result["structuredContent"]["job"]["current"])
        workspace_store.Workspace("team").commit(self.base, {"guide": "modified"})
        replay = session.invoke("workspace_evidence", {"jobId": key, "key": "touchrig.json"})["structuredContent"]
        self.assertEqual(replay["touchrig"], state)
        self.assertEqual(replay["job"]["revision"], self.base)
        self.assertFalse(replay["job"]["current"])
        for op in ("job.spec", "job.cancel", "job.events", "job.get"):
            self.raises("ACCESS_DENIED", reviewer.call, op, jobId=key)
        for file in ("acceptance.json", "ios.mp4", "log", "../screen.png"):
            self.raises("ACCESS_DENIED", reviewer.call, "job.artifact", jobId=key, path=file)
        self.raises("ACCESS_DENIED", reviewer.call, "job.result", jobId="a" * 32)
        self.raises("INVALID_ARGUMENT", session.invoke, "workspace_evidence", {"jobId": "b" * 32})
        access.revoke(grant["grantId"])
        self.raises("AUTH_FAILED", session.invoke, "workspace_evidence", {"jobId": key})

    def test_native_failure_discloses_a_step_and_code_without_worker_details(self):
        key = cloud_queue.submit("team", self.base, {"kind": "ios"}, "fail")["jobId"]
        job = cloud_queue.claim("mac", ["ios"])["job"]
        cloud_queue.finish(
            "mac",
            key,
            job["lease"],
            {"phase": "failed", "error": "ASSERTION_FAILED", "failedStep": 3, "log": "private"},
            {},
        )
        grant = access.agent("team", "reviewer", ["guide"], [], check=True, evidence=[key])
        reviewer = OfflineClient(grant["token"])
        self.assertEqual(
            reviewer.call("job.result", jobId=key)["report"],
            {"phase": "failed", "error": "ASSERTION_FAILED", "failedStep": 3},
        )
        self.raises("ACCESS_DENIED", reviewer.call, "job.cancel", jobId=key)
        self.assertEqual(reviewer.call("job.list")["jobs"], [])
        other = cloud_queue.submit("team", self.base, {"kind": "exec", "argv": ["true"]}, "process")["jobId"]
        process = cloud_queue.claim("linux", ["exec"])["job"]
        cloud_queue.finish("linux", other, process["lease"], {"phase": "completed", "exitCode": 0}, {})
        self.raises("INVALID_ARGUMENT", access.agent, "team", "reader", ["guide"], [], evidence=[other])

    def test_catalog_is_scoped_even_for_read_only_grants(self):
        reader = access.agent("team", "reader", ["guide"], [])
        session = cloud_mcp.Session(OfflineClient(reader["token"]))
        self.assertEqual(set(session.tools), {"workspace_status", "workspace_diff", "workspace_read"})
        self.assertNotIn("view.swift", encode(session.tools))
        self.assertEqual(
            self.invoke("workspace_status"),
            {
                "name": "team",
                "revision": self.base,
                "read": ["guide", "new", "view.swift"],
                "edit": ["new", "view.swift"],
                "check": True,
            },
        )
        self.assertFalse(self.session.tools["job_submit"]["annotations"]["readOnlyHint"])
        self.assertTrue(self.session.tools["job_result"]["annotations"]["readOnlyHint"])

    def test_invalid_scope_or_injected_inputs_never_leave_bridge(self):
        for name, args in (
            ("workspace_read", {"path": "private"}),
            ("workspace_diff", {"path": "../guide"}),
            ("workspace_read", {"path": "guide", "name": "other"}),
            ("workspace_status", {"url": "https://invalid"}),
            ("workspace_write", {"path": "guide", "base": self.base, "text": "no"}),
            ("workspace_commit", {"changes": {"new": "ok", "guide": "bad"}, "base": self.base}),
            ("workspace_commit", {"changes": {}, "base": self.base}),
            ("workspace_edit", {"path": "view.swift", "before": "1", "after": "2"}),
            ("workspace_merge", {}),
            ("workspace_checkout", {}),
            ("worker_claim", {}),
            ("job_submit", {**self.submit, "spec": {"kind": "exec"}}),
            ("job_submit", {**self.submit, "priority": 1}),
            ("job_submit", {**self.submit, "checks": [{"path": "private"}]}),
            ("job_submit", {**self.submit, "checks": [{"path": "guide", "contains": "a", "excludes": "b"}]}),
            ("job_submit", {**self.submit, "checks": [{"path": "guide", "contains": "文" * 2048}]}),
            ("job_submit", {k: v for k, v in self.submit.items() if k != "requestId"}),
            ("job_get", {"jobId": "bad"}),
            ("job_result", {"jobId": self.base, "path": "private"}),
        ):
            with self.subTest(name=name):
                self.raises("INVALID_ARGUMENT", self.session.invoke, name, args)
        self.assertEqual(self.client.sent, [{"op": "auth.me", "args": {}}])

    def test_revision_bound_read_diff_edit_commit_and_write(self):
        self.assertEqual(self.invoke("workspace_read", path="guide", at=self.base, offset=4)["text"], "only")
        edit = self.invoke("workspace_edit", base=self.base, path="view.swift", before="1", after="2")
        args = {"base": edit["revision"], "changes": {"view.swift": "title", "new": "new text"}}
        self.invoke("workspace_commit", **args)
        self.raises("STALE_WORKSPACE", self.session.invoke, "workspace_commit", args)
        delta = self.invoke("workspace_diff", path="view.swift", base=self.base)
        self.assertIn("+title", delta["patch"])
        self.assertNotIn("new text", encode(delta))
        self.invoke("workspace_write", base=delta["revision"], path="new", text="")
        self.assertEqual(self.invoke("workspace_read", path="new")["text"], "")

    def test_only_grant_owned_inspections_and_request_retries(self):
        job = self.invoke("job_submit", **self.submit)
        self.assertEqual(job["kind"], "inspect")
        self.assertEqual(job, self.invoke("job_submit", **self.submit))
        other = access.agent("team", "peer", ["view.swift"], [], check=True)
        session = cloud_mcp.Session(OfflineClient(other["token"]))
        self.assertEqual(session.invoke("job_list", {})["structuredContent"]["jobs"], [])
        key = {"jobId": job["jobId"]}
        for tool in ("job_get", "job_cancel", "job_result"):
            self.raises("ACCESS_DENIED", session.invoke, tool, key)
        self.assertEqual(self.invoke("job_get", **key), job)
        self.assertEqual(self.invoke("job_list")["jobs"], [job])
        self.assertEqual(self.invoke("job_cancel", **key)["phase"], "cancelled")

    def test_pinned_report_after_head_moves_and_untrusted_artifact(self):
        job = self.invoke("job_submit", **self.submit)
        claim = cloud_queue.claim("linux", ["inspect"])["job"]
        root = self.root / "input"
        workspace_store.Workspace("team").checkout(root, self.base)
        report, artifacts = cloud_inspect.inspect(root, claim["spec"])
        cloud_queue.finish("linux", job["jobId"], claim["lease"], report, artifacts)
        self.invoke("workspace_write", base=self.base, path="view.swift", text="2")
        result = self.invoke("job_result", jobId=job["jobId"])
        self.assertFalse(result["job"]["current"])
        self.assertEqual(result["job"]["revision"], self.base)
        self.assertEqual(result["report"]["phase"], "failed")
        self.assertEqual(
            result["inspection"], [{"path": "view.swift", "check": "contains", "index": 0, "passed": False}]
        )
        self.assertNotIn(claim["lease"], encode(result))
        with patch.object(self.client, "artifact", return_value=b'{"results":[{"path":"private"}]}'):
            self.raises("ACCESS_DENIED", self.session.invoke, "job_result", {"jobId": job["jobId"]})

    def test_stdio_advertises_scoped_tools_and_no_profile(self):
        requests = [
            ("initialize", {}),
            ("tools/list", {}),
            ("tools/call", {"name": "workspace_status"}),
            ("tools/call", {"name": "workspace_read", "arguments": {"path": "private"}}),
            ("tools/call", {"name": "harbor_call"}),
        ]
        lines = [
            encode({"jsonrpc": "2.0", "id": i, "method": m, "params": p}) for i, (m, p) in enumerate(requests)
        ]
        stdin = SimpleNamespace(buffer=io.BytesIO(("\n".join(lines) + "\n").encode()))
        with patch("sys.stdin", stdin), patch("sys.stdout", io.StringIO()) as output:
            self.assertEqual(cloud_mcp.serve(self.client), 0)
        text = output.getvalue()
        for private in (
            self.client.profile["url"],
            self.grant["token"],
            self.grant["grantId"],
            str(self.root),
            "hidden",
        ):
            self.assertNotIn(private, text)
        replies = [parse_json(line) for line in text.splitlines()]
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "simharbor-cloud-agent")
        self.assertEqual({r["name"] for r in replies[1]["result"]["tools"]}, set(self.session.tools))
        self.assertEqual(replies[2]["result"]["structuredContent"]["revision"], self.base)
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertEqual(replies[4]["error"]["code"], -32602)

    def test_worker_diagnostics_are_never_forwarded_as_inspection_fields(self):
        job = self.invoke("job_submit", **self.submit)
        claim = cloud_queue.claim("linux", ["inspect"])["job"]
        private = "https://private.invalid/path"
        report = {"phase": "blocked", "error": private, "checks": {"url": private}, "raw": private}
        cloud_queue.finish("linux", job["jobId"], claim["lease"], report, {})
        result = self.invoke("job_result", jobId=job["jobId"])
        self.assertEqual(result["report"], {"phase": "blocked"})
        self.assertNotIn(private, encode(result))
