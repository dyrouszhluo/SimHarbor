"""Observe a fresh debug HAP on the main Ark VM through a job-scoped forward."""

import base64
import contextlib
import hashlib
import re
import secrets
import socket
import time

from .cloud_debug import DEPTH, _evidence, _frame
from .common import encode, parse_json
from .errors import Failure, require

HOST = "127.0.0.1"
# A cold VM can take longer than five seconds to answer HDC during a parallel build.
HDC_TIMEOUT = 10


@contextlib.contextmanager
def _forward(device, pid):
    with socket.socket() as reservation:
        reservation.bind((HOST, 0))
        port = reservation.getsockname()[1]
    local, remote = f"tcp:{port}", f"ark:{pid}@Debugger"

    def owned():
        listing = device._command("fport", "ls", timeout=HDC_TIMEOUT)
        return any(line.split() == [device.target, local, remote, "[Forward]"] for line in listing.splitlines())

    try:
        # A lost acknowledgment can still leave a real forward. Check the
        # target, local port and VM in finally without ever resending the add.
        ack = device._command("fport", local, remote, timeout=HDC_TIMEOUT)
        if "Forwardport result:OK" not in ack or not owned():
            raise Failure("FORWARD_MISMATCH", "Cannot verify the Ark debugger mapping.", 3)
        yield port
    finally:
        if owned():
            device._command("fport", "rm", local, remote, timeout=HDC_TIMEOUT)
            if owned():
                raise Failure("FORWARD_ACTIVE", "Ark debugger mapping is still present.", 3)


class _Ark:
    """Ark uses a direct WebSocket, one unfragmented JSON text frame per message."""

    def __init__(self, conn, port):
        self.conn = conn
        self.action = "handshake"
        self.deadline = time.monotonic() + 10
        self.buffer = bytearray()
        self.remaining = 4 << 20
        self.paused = False
        self.scripts = {}
        key = base64.b64encode(secrets.token_bytes(16))
        conn.sendall(
            f"GET / HTTP/1.1\r\nHost: {HOST}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n".encode()
            + b"Sec-WebSocket-Key: "
            + key
            + b"\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        header = bytearray()
        while not header.endswith(b"\r\n\r\n"):
            if len(header) >= 4096:
                raise ValueError
            header.extend(self._read(1))
        status, *lines = header.split(b"\r\n")
        headers = {k.lower(): v.strip() for k, _, v in (bytes(line).partition(b":") for line in lines)}
        digest = hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
        if (
            not status.startswith(b"HTTP/1.1 101 ")
            or headers.get(b"upgrade", b"").lower() != b"websocket"
            or headers.get(b"connection", b"").lower() != b"upgrade"
            or headers.get(b"sec-websocket-accept") != base64.b64encode(digest)
        ):
            raise ValueError

    def _read(self, size):
        if size > 1 << 20 or size > self.remaining:
            raise ValueError
        self.remaining -= size
        while len(self.buffer) < size:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise socket.timeout
            self.conn.settimeout(left)
            data = self.conn.recv(16384)
            if not data:
                raise ValueError
            self.buffer.extend(data)
        result = bytes(self.buffer[:size])
        del self.buffer[:size]
        return result

    def send(self, number, method, **params):
        body = encode({"id": number, "method": method, "params": params}).encode()
        if len(body) > 4096:
            raise ValueError
        mask = secrets.token_bytes(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(body))
        length = bytes([0x80 | len(body)]) if len(body) < 126 else b"\xfe" + len(body).to_bytes(2, "big")
        self.conn.sendall(b"\x81" + length + mask + masked)

    def wait(self, number, event=None, *, script=None, after_resume=False):
        # Ark may send the event before or after the command acknowledgement.
        result = {} if number is None else None
        notice = None
        resumed = False
        for _ in range(2048):
            tag, size = self._read(2)
            if tag != 0x81 or size > 127:
                raise ValueError
            if size >= 126:
                size = int.from_bytes(self._read(2 if size == 126 else 8), "big")
            msg = parse_json(self._read(size))
            if not isinstance(msg, dict):
                raise ValueError
            if "id" in msg:
                if type(msg["id"]) is not int or msg["id"] != number or "error" in msg or result is not None:
                    raise ValueError
                result = msg.get("result")
                if not isinstance(result, dict) or "code" in result:
                    raise ValueError
            elif msg.get("method") == "Debugger.scriptParsed":
                info = msg["params"]
                url, identifier = info["url"], info["scriptId"]
                if type(url) is str and url.endswith("/editor/Project.ts"):
                    if not isinstance(identifier, str) or not identifier.isdecimal() or len(url) > 256:
                        raise ValueError
                    if self.scripts.setdefault(url, identifier) != identifier:
                        raise ValueError
            elif msg.get("method") in ("Debugger.paused", "Debugger.resumed"):
                self.paused = msg["method"] == "Debugger.paused"
                if after_resume:
                    if self.paused != resumed or notice is not None:
                        raise ValueError
                    resumed = True
                if msg["method"] == event:
                    notice = msg["params"]
            if (
                result is not None
                and (not event or notice is not None)
                and (not script or script in self.scripts)
            ):
                return notice if event else result
        raise ValueError


def _details(ark, stop):
    ark.action = "stack"
    stack = stop["callFrames"]
    if not ark.paused or not isinstance(stack, list) or not stack:
        raise ValueError
    frames = []
    for frame in stack[:DEPTH]:
        file = frame["url"].rsplit("/", 1)[-1]
        line = frame["location"]["lineNumber"]
        if type(line) is not int:
            raise ValueError
        frames.append(_frame(frame["functionName"], file if file.endswith((".ets", ".ts")) else "", line + 1))
    variables = None
    for scope in stack[0].get("scopeChain", [])[:8]:
        if scope["type"] == "local":
            ref = scope["object"].get("objectId")
            if isinstance(ref, str) and re.fullmatch("[0-9]{1,16}", ref):
                ark.action = "variables"
                ark.send(5, "Runtime.getProperties", objectId=ref, ownProperties=True)
                properties = ark.wait(5).get("result")
                if isinstance(properties, list):
                    variables = len(properties)
            break
    return frames, variables


@contextlib.contextmanager
def _session(ark, resume, disable):
    """Do not let disable race a pending resume acknowledgement on the Ark VM."""
    ark.action = "attach"
    ark.send(1, "Runtime.enable")
    ark.wait(1)
    ark.send(2, "Debugger.enable")
    try:
        yield
    except Exception:
        # A failed observation must not be converted into a successful one by
        # a later stop. Attempt release without losing the original action.
        if ark.paused:
            with contextlib.suppress(OSError, ValueError):
                ark.send(resume, "Debugger.resume")
        with contextlib.suppress(OSError, ValueError):
            ark.send(disable, "Debugger.disable")
        raise
    ark.action = "continue"
    try:
        if not ark.paused:
            raise ValueError
        ark.send(resume, "Debugger.resume")
        ark.wait(resume, "Debugger.resumed")
        if ark.paused:
            raise ValueError
    finally:
        ark.send(disable, "Debugger.disable")
    ark.action = "detach"
    ark.wait(disable)
    if ark.paused:
        raise ValueError


def _observe(ark):
    with _session(ark, 6, 7):
        ark.wait(2)
        ark.action = "entry"
        ark.send(3, "Runtime.runIfWaitingForDebugger")
        stop = ark.wait(3, "Debugger.paused")
        if not ark.paused or stop["reason"] != "Break on start":
            raise ValueError
        # The initial pause can be in a synthetic prologue with lineNumber -1.
        if stop["callFrames"][0]["location"]["lineNumber"] == -1:
            ark.send(4, "Debugger.stepInto")
            stop = ark.wait(4, "Debugger.paused")
        frames, variables = _details(ark, stop)
    return frames, variables


def _split(ark, point, tap):
    with _session(ark, 9, 10):
        # On reattach, scriptParsed can arrive on either side of the reply.
        ark.action = "script"
        ark.wait(2, script=point.url)
        script = ark.scripts[point.url]
        ark.action = "breakpoint"
        ark.send(3, "Debugger.setBreakpointByUrl", url=point.url, lineNumber=point.generated, columnNumber=0)
        result = ark.wait(3)
        bp = result["breakpointId"]
        if bp != f"id:{point.generated}:0:{point.url}" or not any(
            p["scriptId"] == script and p["lineNumber"] == point.generated for p in result["locations"]
        ):
            raise ValueError
        ark.action = "trigger"
        tap()
        ark.deadline = time.monotonic() + 15
        ark.action = "hit"
        stop = ark.wait(None, "Debugger.paused")
        # On a cold reattach Ark may pause first in the synthetic Index
        # prologue. Resume this single known stop on the same VM without
        # ever replaying the tap. Only the real mapped split can pass.
        first = stop["callFrames"][0]
        if (
            stop.get("reason") == "Break on start"
            and stop.get("hitBreakpoints") == []
            and len(stop["callFrames"]) == 1
            and first["url"] == point.url.removesuffix("editor/Project.ts") + "pages/Index.ts"
            and first["location"]["lineNumber"] == -1
            and first["location"]["columnNumber"] == 0
        ):
            ark.action = "entry"
            ark.send(11, "Debugger.resume")
            stop = ark.wait(11, "Debugger.paused", after_resume=True)
        ark.action = "location"
        frame = stop["callFrames"][0]
        location = frame["location"]
        hit = f"id:{point.generated}:{location['columnNumber']}:{point.url}"
        if not (
            hit in stop["hitBreakpoints"]
            and frame["functionName"] == "split"
            and frame["url"] == point.url
            and location["scriptId"] == script
            and location["lineNumber"] == point.generated
        ):
            raise ValueError
        ark.deadline = time.monotonic() + 10
        frames, variables = _details(ark, stop)
        frames[0] = _frame("split", "Project.ets", point.original)
        ark.action = "remove"
        ark.send(8, "Debugger.removeBreakpoint", breakpointId=bp)
        ark.wait(8)
    return frames, variables


def _inspect(port, observe=_observe):
    ark = None

    def problem(code="ARK_DEBUG_FAILED"):
        action = ark.action if ark else "handshake"
        return Failure(code, f"Cannot confirm Ark debugger operation {action}.", 3, debugAction=action)

    try:
        with socket.create_connection((HOST, port), timeout=3) as conn:
            ark = _Ark(conn, port)
            return observe(ark)
    except socket.timeout:
        raise problem("DEBUG_TIMEOUT") from None
    except Failure as exc:
        if exc.code in (
            "PROCESS_CHANGED",
            "TARGET_NOT_UNIQUE",
            "TARGET_UNAVAILABLE",
            "UI_TIMEOUT",
            "HDC_LOST",
            "NOT_HITTABLE",
        ):
            raise problem(exc.code) from None
        raise problem() from None
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise problem() from None


def launch(device, ability="EntryAbility"):
    return start(device, ability)[1]


def start(device, ability):
    require(isinstance(ability, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,127}", ability), "ability name")

    def process():
        return device._command("shell", "pidof", device.bundle, timeout=HDC_TIMEOUT)

    if process():
        raise Failure("APP_RUNNING", "Debug launch requires a fresh app process.", 3)
    ack = device._command("shell", "aa", "start", "-b", device.bundle, "-a", ability, "-D", timeout=HDC_TIMEOUT)
    if "start ability successfully" not in ack.lower():
        raise Failure("LAUNCH_FAILED", "Ability debug launch was not acknowledged.", 3)
    deadline = time.monotonic() + HDC_TIMEOUT
    pid = process()
    while not pid and time.monotonic() < deadline:
        time.sleep(0.1)
        pid = process()
    if not re.fullmatch("[1-9][0-9]{0,8}", pid):
        raise Failure("NO_PID", "Expected a single Ark app process.", 3)
    try:
        # pidof can succeed before Ark has registered its debugger with HDC.
        # A premature fport can report OK but refuse every connection.
        while pid not in device._command("jpid", timeout=HDC_TIMEOUT).split():
            if time.monotonic() >= deadline:
                raise Failure("DEBUG_UNAVAILABLE", "Ark did not register the launched process.", 3)
            time.sleep(0.1)
        with _forward(device, pid) as port:
            if process() != pid:
                raise Failure("PROCESS_CHANGED", "Application restarted before debugging.", 3)
            frames, variables = _inspect(port)
        deadline = time.monotonic() + 10
        while device._active() != [device.bundle]:
            if time.monotonic() >= deadline:
                raise Failure("APP_NOT_FOREGROUND", "Debug launch did not reach the foreground.", 3)
            time.sleep(0.2)
        if process() != pid:
            raise Failure("PROCESS_CHANGED", "Application restarted while debugging.", 3)
        return pid, {**_evidence("ark-cdp", 1, frames, variables), "forwardRemoved": True}
    except (Failure, OSError):
        # A failed handshake can leave the fresh -D process waiting forever.
        if process() == pid:
            device.stop()
        raise


def split(device, pid, point):
    def same_app():
        return device._command("shell", "pidof", device.bundle, timeout=HDC_TIMEOUT) == pid

    def tap():
        if not same_app():
            raise Failure("PROCESS_CHANGED", "The editor restarted before the split.", 3)
        device.interact("ui.tap", {"target": "tool_split"})

    if not same_app() or pid not in device._command("jpid", timeout=HDC_TIMEOUT).split():
        raise Failure("PROCESS_CHANGED", "The launched Ark process is unavailable.", 3)
    with _forward(device, pid) as port:
        if not same_app():
            raise Failure("PROCESS_CHANGED", "The launched Ark process changed.", 3)
        frames, variables = _inspect(port, lambda ark: _split(ark, point, tap))
    if not same_app() or device._active() != [device.bundle]:
        raise Failure("PROCESS_CHANGED", "The editor restarted or left the foreground.", 3)
    return {**_evidence("ark-cdp", 1, frames, variables), "forwardRemoved": True}
