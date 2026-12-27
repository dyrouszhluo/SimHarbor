import base64
import hashlib
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from apploop.inspect_app import validate_result  # noqa: E402

LINE = 400000


class Server(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/set-cookie":
            return self.reply(200, b"ok", [("Set-Cookie", "lab=1; Path=/")])
        if self.path == "/cookie":
            return self.reply(200, self.headers.get("Cookie", "none").encode())
        if self.path.startswith("/redirect"):
            self.reply(302, b"moved", [("Location", "/lab?token=next")])
        elif self.path == "/auth" and "Authorization" not in self.headers:
            self.reply(401, b"no", [("WWW-Authenticate", 'Basic realm="lab"')])
        elif self.path == "/header":
            self.reply(200, self.headers.get("X-Lab", "").encode())
        elif self.path == "/big":
            self.reply(200, b"\x01" * 300_000, [("Content-Type", "application/octet-stream")])
        elif self.path == "/slow":
            time.sleep(1.5)
            self.reply(200, b"late")
        else:
            self.reply(200, b'{"ok":true,"refresh_token":"synthetic-15"}',
                       [("Content-Type", "application/json"), ("Set-Cookie", "s=synthetic-16")])

    def do_POST(self):
        length = len(self.rfile.read(int(self.headers["Content-Length"])))
        self.reply(200, json.dumps({"length": length}).encode(), [("Content-Type", "application/json")])


class Peer:
    def __init__(self, connection):
        self.connection, self.buffer, self.counter = connection, bytearray(), 0

    def read(self):
        while b"\n" not in self.buffer:
            data = self.connection.recv(65536)
            if not data:
                raise EOFError
            self.buffer.extend(data)
        line, _, self.buffer = self.buffer.partition(b"\n")
        assert len(line) <= LINE, len(line)
        return json.loads(line)

    def write(self, frame):
        self.connection.sendall(json.dumps(frame, separators=(",", ":")).encode() + b"\n")

    def send(self, kind, params):
        self.counter += 1
        identity = f"{self.counter:032x}"
        self.write({"type": "inspect", "id": identity, "kind": kind, "params": params})
        return identity

    def answer(self, identity):
        while True:
            frame = self.read()
            if frame.get("id") == identity:
                return frame

    def inspect(self, kind, params=None):
        params = params or {}
        frame = self.answer(self.send(kind, params))
        assert frame["type"] == "inspection" and frame["kind"] == kind, (kind, params, frame)
        validate_result(kind, params, frame["result"])
        return frame["result"]

    def fails(self, kind, params, code):
        frame = self.answer(self.send(kind, params))
        assert frame.get("error") == {"code": code} and frame["ok"] is False, (kind, params, code, str(frame)[:300])


def handshake(listener, key):
    connection, _ = listener.accept()
    connection.settimeout(20)
    peer = Peer(connection)
    hello = peer.read()
    nonce = secrets.token_hex(16)
    transcript = f'{hello["nonce"]}:{nonce}:{hello["processInstance"]}:{hello["pid"]}:ios:{hello["appId"]}'

    def proof(side):
        return hmac.new(key.encode(), f"{side}:{transcript}".encode(), hashlib.sha256).hexdigest()

    peer.write({"type": "challenge", "nonce": nonce, "proof": proof("host")})
    assert peer.read() == {"type": "auth", "proof": proof("app")}
    return peer


def exercise(peer):
    process = peer.inspect("process")
    assert process["memory"]["footprintBytes"] > 0 and process["cpu"]["threadCount"] >= 1
    assert len(process["cpu"]["threads"]) <= 10 and process["uptimeMs"] > 0

    peer.fails("screen", {}, "INSPECT_UNAVAILABLE")
    peer.fails("push", {}, "INSPECT_UNAVAILABLE")
    for kind, params in (("process", {"x": 1}), ("other", {}), ("screen", {"views": 1}), ("storage", {"limit": 5}),
                         ("storage", {"key": "a", "path": "b"}), ("database", {"sql": "select 1"}),
                         ("network", {"seq": 1, "limit": 1}), ("network", {"limit": 101}), ("network", {"after": True}),
                         ("storage", {"path": "Documents/lab.json", "limit": 65537})):
        peer.fails(kind, params, "INVALID_ARGUMENTS")

    storage = peer.inspect("storage")
    assert storage["truncated"] is True and 0 < len(storage["files"]) <= 1000
    assert {"name", "authToken", "nested", "blob"} <= {row["key"] for row in storage["defaults"]}
    assert not any("escape" in row["path"] or "outside" in row["path"] for row in storage["files"])
    assert peer.inspect("storage", {"key": "authToken"})["value"] == "[REDACTED]"
    nested = peer.inspect("storage", {"key": "nested"})["value"]
    assert nested == {"password": "[REDACTED]", "ok": 1, "otpCode": "[REDACTED]", "hotpath": "kept"}
    assert peer.inspect("storage", {"key": "blob"})["value"] == {"access_token": "[REDACTED]", "n": 1}
    peer.fails("storage", {"key": "missing"}, "INSPECT_NOT_FOUND")

    def content(path, **extra):
        result = peer.inspect("storage", {"path": path, **extra})
        raw = result["content"]
        return result, base64.b64decode(raw) if result["encoding"] == "base64" else raw.encode()

    lab = content("Documents/lab.json")[1]
    assert b"synthetic" not in lab and json.loads(lab)["b"] == 2
    assert content("Library/state.plist")[1] == b'{"n":3,"sessionKey":"[REDACTED]"}'
    assert content("Documents/secrets.txt")[1] == b"[REDACTED]"
    assert content("Documents/lab.sqlite")[1] == b"[REDACTED]"
    whole, offset = b"", 0
    while offset is not None:
        result, part = content("Documents/wide.txt", offset=offset, limit=33)
        assert result["encoding"] == "utf8" and result["bytes"] == 200
        whole, offset = whole + part, result["next"]
    assert whole.decode() == "é" * 100
    result, part = content("Documents/control.bin", limit=65536)
    assert part == b"\x01" * 65536 and result["next"] == 65536
    for path in ("/etc/hosts", "../x", "Documents/../../x", "Documents/escape", "Documents/outside/hosts"):
        peer.fails("storage", {"path": path}, "INVALID_ARGUMENTS")
    peer.fails("storage", {"path": "Documents/missing"}, "INSPECT_NOT_FOUND")
    peer.fails("storage", {"path": "Documents"}, "INVALID_ARGUMENTS")

    db = "Documents/lab.sqlite"
    assert db in [row["path"] for row in peer.inspect("database")["databases"]]  # URLCache adds its own
    tables = peer.inspect("database", {"path": db})["tables"]
    assert [(row["name"], row["rows"]) for row in tables] == [("notes", 3), ("wide", 300)]

    def query(sql, **extra):
        return peer.inspect("database", {"path": db, "sql": sql, **extra})

    notes = query("SELECT * FROM notes ORDER BY id; -- done")
    assert notes["columns"] == ["id", "title", "token", "data"] and not notes["truncated"]
    assert notes["rows"][0] == [1, "one", "[REDACTED]", {"blobBytes": 2}]
    assert "synthetic" not in json.dumps(notes)
    aliased = query("SELECT token AS t, upper(token), (SELECT group_concat(token) FROM notes) FROM notes")
    assert "synthetic" not in json.dumps(aliased).lower()
    assert query("SELECT id FROM notes", limit=1) == {"path": db, "columns": ["id"], "rows": [[1]], "truncated": True}
    assert query("PRAGMA table_info(notes)")["rows"] and query("PRAGMA user_version")["rows"] == [[0]]
    big = query("SELECT v FROM wide", limit=200)
    assert big["truncated"] and 0 < len(big["rows"]) < 200
    for sql in ("DELETE FROM notes", "UPDATE notes SET title='x'", "DROP TABLE notes", "SELECT 1; DELETE FROM notes",
                "ATTACH DATABASE ':memory:' AS m", "DETACH DATABASE main", "PRAGMA user_version=5",
                "PRAGMA journal_mode=WAL", "PRAGMA wal_checkpoint", "BEGIN", "VACUUM",
                "SELECT load_extension('x')", "nonsense"):
        peer.fails("database", {"path": db, "sql": sql}, "INVALID_ARGUMENTS")
    started = time.monotonic()
    peer.fails("database", {"path": db, "sql": "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n) "
                            "SELECT count(*) FROM n"}, "INSPECT_FAILED")
    assert time.monotonic() - started < 3
    assert query("SELECT count(*) FROM notes")["rows"] == [[3]]
    peer.fails("database", {"path": "Documents/lab.json"}, "INVALID_ARGUMENTS")
    peer.fails("database", {"path": "../x"}, "INVALID_ARGUMENTS")

    network = peer.inspect("network", {"limit": 100})
    assert network["enabled"] and network["dropped"] == 0 and "synthetic" not in json.dumps(network)
    rows = network["requests"]
    print("\n".join(f'  {r["seq"]} {r["method"]} {r["url"]} {r["status"]} {r["state"]} {r["requestBytes"]}/'
                    f'{r["responseBytes"]} {r["error"]}' for r in rows))
    details = [peer.inspect("network", {"seq": row["seq"]}) for row in rows]
    assert "synthetic" not in json.dumps(details)

    def find(part, **match):
        return [d for d in details if part in d["url"] and all(d[k] == v for k, v in match.items())]

    lab = find("/lab?token=[REDACTED]&q=1")[0]
    assert lab["state"] == "finished" and lab["status"] == 200 and lab["mime"] == "application/json"
    assert json.loads(lab["responseBody"]["content"]) == {"ok": True, "refresh_token": "[REDACTED]"}
    assert lab["responseHeaders"]["Set-Cookie"] == "[REDACTED]"
    echoes = find("/echo")
    assert "[REDACTED]" in echoes.pop(0)["requestBody"]["content"]  # multipart
    assert [d["requestBytes"] for d in echoes] == [38, 25, 6 << 20]
    assert echoes[0]["requestHeaders"]["Authorization"] == "[REDACTED]"
    assert json.loads(echoes[0]["requestBody"]["content"]) == {"user": "a", "password": "[REDACTED]"}
    assert echoes[1]["requestBody"]["content"] == "user=a&token=[REDACTED]"
    assert echoes[2]["requestBody"]["truncated"] and len(echoes[2]["requestBody"]["content"]) <= 65536
    assert [d["state"] for d in find("/redirect", status=302)] == ["finished", "finished"]
    assert find("/auth", status=200) and find("/auth", status=401)
    large = find("/big")[0]
    assert large["responseBytes"] == 300_000 and large["responseBody"]["truncated"]
    assert find("/refused", state="failed")[0]["error"].startswith("NSURLErrorDomain -1004")
    assert find("/slow", state="cancelled")
    assert peer.inspect("network", {"after": network["nextAfter"]})["requests"] == []
    peer.fails("network", {"seq": 9999}, "INSPECT_NOT_FOUND")

    # A stuck main thread does not stop reads that need no UIKit, or heartbeats.
    peer.write({"type": "request", "id": "f" * 32, "action": "perform", "params": {"name": "stall"}})
    started = time.monotonic()
    peer.inspect("process")
    assert time.monotonic() - started < 3
    assert peer.answer("f" * 32)["ok"]
    peer.write({"type": "request", "id": "e" * 32, "action": "perform", "params": {"name": "cleanup"}})
    assert peer.answer("e" * 32)["ok"]


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as raw, socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(30)
        key = secrets.token_hex(32)
        env = {**os.environ, "APPLOOP_RUNTIME": "1", "APPLOOP_STREAM_KEY": key, "CFFIXED_USER_HOME": raw,
               "APPLOOP_STREAM_PORT": str(listener.getsockname()[1]), "LAB_PORT": str(server.server_address[1])}
        with subprocess.Popen([sys.argv[1]], env=env) as process:
            try:
                exercise(handshake(listener, key))
            finally:
                process.terminate()
                # The preferences daemon ignores the redirected home.
                subprocess.run(["defaults", "delete", "dev.apploop.runtime-inspect-test"], capture_output=True)
                (Path.home() / "Library/Preferences/dev.apploop.runtime-inspect-test.plist").unlink(missing_ok=True)
    server.shutdown()
    print("RuntimeKit inspection tests passed")


if __name__ == "__main__":
    main()
