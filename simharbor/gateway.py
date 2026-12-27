"""The Docker container initiates requests over stdin/stdout. No inbound Mac listener is needed."""

import concurrent.futures
import contextvars
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid

from .api import MAX_REQUEST, MAX_RESPONSE, Server, execute
from .common import encode, parse_json, stop_process
from .console_relay import HostConsole, RemoteConsole
from .errors import Failure, require

LOOPBACK = "127.0.0.1"


def send(stream, data):
    stream.write((encode(data) + "\n").encode())
    stream.flush()


def lost():
    return {
        "ok": False,
        "error": {"code": "WORKER_LOST", "message": "Host disconnected. Check state.", "written": "unknown"},
        "exitCode": 4,
    }


class Pipe:
    """Linux side. Correlation IDs allow an observation to finish while a long build is running."""

    def __init__(self):
        self.pending = {}
        self.lock = threading.Lock()

    def __call__(self, request):
        key, answer = uuid.uuid4().hex, queue.Queue(1)
        try:
            with self.lock:
                self.pending[key] = answer
                send(sys.stdout.buffer, {"id": key, "request": request})
            return answer.get(timeout=3600)
        except (OSError, queue.Empty):
            return lost()
        finally:
            with self.lock:
                self.pending.pop(key, None)

    def receive(self, server):
        try:
            while True:
                line = sys.stdin.buffer.readline(MAX_RESPONSE + 1)
                if not line or len(line) > MAX_RESPONSE:
                    return
                response = parse_json(line)
                with self.lock:
                    answer = self.pending.get(response["id"])
                    if answer and answer.empty():
                        answer.put_nowait(response["response"])
        finally:
            server.shutdown()


def gateway():
    config = parse_json(sys.stdin.buffer.readline(4096))
    peer = Pipe()
    local = RemoteConsole(peer) if config.get("console") else None
    with Server(("0.0.0.0", 8080), config["token"], peer, config["port"], local=local) as server:
        send(sys.stdout.buffer, {"ready": True})
        threading.Thread(target=peer.receive, args=(server,), daemon=True).start()
        server.serve_forever()


def announce(port, token):
    print(f"http://{LOOPBACK}:{port}/#{token}", flush=True)


def check_port(port):
    """Let a just-closed HTTP connection drain without claiming a live listener."""
    try:
        with socket.socket() as check:
            check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            check.bind((LOOPBACK, port))
            check.listen(1)
    except OSError as exc:
        raise Failure(
            "PORT_UNAVAILABLE", f"Cannot listen on {LOOPBACK}:{port}. Choose a free --port.", 3
        ) from exc


def relay(session, port, token, local=None):
    from . import containers

    console = HostConsole(local) if local else None
    name, args = containers.command(port=port)
    lock = threading.Lock()
    slots = threading.BoundedSemaphore(12)

    def reply(key, request):
        try:
            if console and type(request) is dict and "console" in request:
                data = console(request)
            else:
                data = execute(session, request)
            if len(encode(data).encode()) > MAX_RESPONSE - 128:
                data = lost()
            with lock:
                send(proc.stdin, {"id": key, "response": data})
        finally:
            slots.release()

    try:
        with subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True
        ) as proc:
            try:
                send(proc.stdin, {"port": port, "token": token, "console": bool(console)})
                first = proc.stdout.readline(1024)
                if not first or parse_json(first) != {"ready": True}:
                    raise Failure("GATEWAY_START", "Docker gateway could not bind its loopback port.", 3)
                # A VM may need a moment to publish the port.
                deadline = time.monotonic() + 25
                while True:
                    try:
                        with socket.create_connection((LOOPBACK, port), timeout=1):
                            break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise Failure("PORT_UNAVAILABLE", "No local Docker port forwarding.", 3) from None
                        time.sleep(0.25)
                announce(port, token)
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                    while True:
                        line = proc.stdout.readline(MAX_REQUEST + 1025)
                        if not line:
                            raise Failure("GATEWAY_EXITED", "The Docker gateway stopped.", 4)
                        require(len(line) <= MAX_REQUEST + 1024, "gateway message")
                        message = parse_json(line)
                        require(
                            type(message) is dict
                            and set(message) == {"id", "request"}
                            and type(message["id"]) is str
                            and len(message["id"]) == 32,
                            "gateway frame",
                        )
                        slots.acquire()
                        # Keep the launcher's trusted cache scope across worker threads.
                        pool.submit(contextvars.copy_context().run, reply, message["id"], message["request"])
            finally:
                stop_process(proc)
    finally:
        if console:
            console.close()
        containers.cleanup(name)


def serve(session, port, docker=False, *, local=None):
    if local and docker:
        require(
            not local.codex and (local.android or local.movie or local.motion),
            "paired devices, fixed movie or Debug animation tools only",
        )
    if local and local.android is not None:
        from .pairing import PairedSession

        session = PairedSession(session, local.android)
    require(type(port) is int and (1024 <= port <= 65535 or port == 0 and not docker), "port")
    token = secrets.token_urlsafe(32)
    try:
        if docker:
            check_port(port)
            return relay(session, port, token, local=local)
        with Server((LOOPBACK, port), token, lambda message: execute(session, message), local=local) as server:
            announce(server.server_port, token)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        if local and getattr(local, "motion", None):
            local.motion.screens.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["gateway"]:
        gateway()
    elif sys.argv[1:] == ["workspace"]:
        from .workspace_guest import run

        run()
    elif sys.argv[1:] == ["example"]:
        import runpy

        runpy.run_path("/opt/harbor/bookmark_driver.py", run_name="__main__")
    else:
        sys.exit("Use ./harbor serve NAME --docker on the Mac to pair this image over stdio.")
