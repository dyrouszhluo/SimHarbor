import contextlib
import hashlib
import http.client
import json
import socket
import tempfile
import threading
from pathlib import Path
from unittest.mock import Mock

from simharbor import api, gateway
from simharbor.client import Client
from simharbor.console_relay import HostConsole, RemoteConsole
from simharbor.errors import Failure
from tests.base import Case


class ConsoleTransport(Case):
    def setUp(self):
        super().setUp()
        self.movie = b"\0\0\0 ftyp" + b"x" * (2 * api.CHUNK)
        self.digest = hashlib.sha256(self.movie).hexdigest()
        self.local = Mock(codex=False)
        self.local.exported = self.exported
        self.local.features.return_value = {"android": True, "movie": "Cutleaf.mp4"}
        self.local.screen.return_value = b"\x89PNG\r\n\x1a\n"
        self.host = HostConsole(self.local)
        self.addCleanup(self.host.close)
        self.remote = RemoteConsole(self.host)

    @contextlib.contextmanager
    def exported(self, platform):
        self.assertIn(platform, ("ios", "android"))
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            file = Path(folder) / "movie.mp4"
            file.write_bytes(self.movie)
            yield file, self.digest

    def test_gateway_reuses_draining_port_but_rejects_live_listener(self):
        with socket.create_server((gateway.LOOPBACK, 0)) as server:
            address = server.getsockname()
            self.raises("PORT_UNAVAILABLE", gateway.check_port, address[1])
            with socket.create_connection(address, timeout=3) as client:
                peer, _ = server.accept()
                with peer:
                    peer.shutdown(socket.SHUT_WR)
                    self.assertEqual(client.recv(1), b"")
        gateway.check_port(address[1])

    def test_no_paths_model_commands_or_foreign_handles(self):
        self.raises("INVALID_ARGUMENT", HostConsole, Mock(codex=True))
        for request in (
            {"console": "open", "platform": "../project"},
            {"console": "open", "platform": "ios", "path": "/private"},
            {"console": "close", "handle": "a" * 32},
            {"console": "chunk", "handle": "/somewhere"},
            {"console": "action", "payload": {"op": "codex.plan", "args": {}}},
            {"console": "shell", "argv": []},
            {"console": "features", "op": "status"},
        ):
            answer = self.host(request)
            self.assertFalse(answer["ok"])
            self.assertEqual(answer["error"]["code"], "INVALID_ARGUMENT")
        self.local.call.assert_not_called()

    def test_movie_is_bounded_and_released_on_abort_and_truncation(self):
        with self.remote.movie_stream("ios") as (size, sha, chunks):
            self.assertEqual((size, sha), (len(self.movie), self.digest))
            self.assertEqual([len(c) for c in chunks], [api.CHUNK, api.CHUNK, 8])
        self.assertFalse(self.host.opened)
        with self.remote.movie_stream("android"), self.remote.movie_stream("ios"):
            self.raises("BUSY", self.remote._request, "open", platform="ios")
            self.assertEqual(len(self.host.opened), 2)
        self.assertFalse(self.host.opened)

        def broken(request):
            if request["console"] == "chunk":
                return {"ok": True, "data": {"chunk": ""}}
            return self.host(request)

        with self.assertRaises(OSError), RemoteConsole(broken).movie_stream("ios") as (_, _, chunks):
            list(chunks)
        self.assertFalse(self.host.opened)

    def test_filtered_errors_and_no_control_plane_on_http(self):
        self.local.call.side_effect = Failure("IO_ERROR", "secret build directory", 4, path="private")
        response = self.host({"console": "action", "payload": {"op": "movie.inspect", "args": {}}})
        self.assertNotIn("secret", json.dumps(response))
        self.assertNotIn("private", json.dumps(response))
        self.assertEqual(response["error"]["code"], "IO_ERROR")
        peer = Mock()
        with api.Server(("127.0.0.1", 0), "demo", peer, local=self.remote) as srv:
            thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{srv.server_port}/#demo"
                client = Client(url)
                self.assertEqual(
                    json.loads(client._request("GET", "/local/features"))["data"]["movie"], "Cutleaf.mp4"
                )
                self.assertEqual(client.android_frame(), self.local.screen.return_value)
                self.assertEqual(client._request("GET", "/local/ios.mp4"), self.movie)
                self.raises("AUTH_REQUIRED", Client(url, token="other").android_frame)
                self.raises(
                    "INVALID_ARGUMENT",
                    client._request,
                    "POST",
                    "/v1/call",
                    b'{"op":"describe","console":"features"}',
                )
                peer.assert_not_called()
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=3)
                try:
                    conn.request(
                        "GET",
                        "/local/features",
                        headers={"Origin": "https://outside.invalid", "Authorization": "Bearer demo"},
                    )
                    with conn.getresponse() as result:
                        self.assertEqual(result.status, 403)
                finally:
                    conn.close()
            finally:
                srv.shutdown()
                thread.join(timeout=1)

    def test_same_session_native_and_docker_features(self):
        self.assertEqual(self.remote.features(), self.local.features())
        self.local.call.return_value = {"phase": "verified"}
        op = {"op": "acceptance.status", "args": {}}
        self.assertEqual(self.remote.call(op), {"phase": "verified"})
        self.local.call.assert_called_once_with(op)
        self.assertEqual(self.remote.screen(), self.local.screen())
