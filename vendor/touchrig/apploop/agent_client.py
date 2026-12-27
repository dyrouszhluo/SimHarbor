"""Minimal Agent Client Protocol transport: newline-delimited JSON-RPC over stdio.

See https://agentclientprotocol.com/protocol/v1/transports . Everything read from
the agent is untrusted; lines, queues and stderr are bounded.
"""
from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import threading

LINE_LIMIT = 4 * 1024 * 1024
BAD_LINE_LIMIT = 50
_STDERR_TAIL = 800
_QUEUE_LIMIT = 256


class Connection:
    """One agent process in its own process group.

    ``on_message(dict)`` runs on the reader thread. ``on_exit(reason, stderr)``
    runs exactly once after the process is gone. ``send`` never blocks.
    """

    def __init__(self, argv, cwd, env, on_message, on_exit):
        self._on_message = on_message
        self._on_exit = on_exit
        self._reason = ""
        self._stderr = b""
        self._outbox = queue.Queue(_QUEUE_LIMIT)
        self.process = subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, start_new_session=True)

    def start(self):
        self._reader = self._thread(self._read)
        self._errors = self._thread(self._drain)
        self._thread(self._write)
        self._waiter = self._thread(self._wait)

    @staticmethod
    def _thread(target):
        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        return thread

    def send(self, message):
        message = {"jsonrpc": "2.0", **message}
        try:
            self._outbox.put_nowait(json.dumps(message, allow_nan=False).encode("utf-8") + b"\n")
        except queue.Full:
            self.fail("Agent 长时间没有读取消息。")

    def fail(self, reason):
        self._reason = self._reason or reason
        self._signal(signal.SIGKILL)

    def _signal(self, number):
        # start_new_session makes the pid the group id, so tools spawned by the
        # agent are signalled too.
        try:
            os.killpg(self.process.pid, number)
        except OSError:
            pass

    def close(self, grace=2.0):
        """Terminate the whole group. Safe to call repeatedly."""
        self._signal(signal.SIGTERM)
        try:
            self.process.wait(grace)
        except subprocess.TimeoutExpired:
            pass
        self._signal(signal.SIGKILL)
        try:
            self.process.wait(grace)
        except subprocess.TimeoutExpired:
            pass

    def _read(self):
        bad = 0
        stream = self.process.stdout
        try:
            while True:
                line = stream.readline(LINE_LIMIT + 1)
                if not line:
                    break
                if len(line) > LINE_LIMIT:
                    self.fail("Agent 发来的单条消息超过大小限制。")
                    break
                if not line.strip():
                    continue
                try:
                    message = json.loads(line.decode("utf-8"))
                    if not isinstance(message, dict):
                        raise ValueError("not an object")
                except (ValueError, RecursionError):
                    bad += 1
                    if bad > BAD_LINE_LIMIT:
                        self.fail("Agent 持续输出无法解析的内容。")
                        break
                    continue
                try:
                    self._on_message(message)
                except Exception:
                    self.fail("无法处理 Agent 发来的消息。")
                    break
        except (OSError, ValueError):
            pass
        # A closed stdout means the conversation is over, even if the process lingers.
        try:
            self.process.wait(1)
        except subprocess.TimeoutExpired:
            self._signal(signal.SIGKILL)

    def _drain(self):
        try:
            while True:
                chunk = self.process.stderr.read1(4096)
                if not chunk:
                    break
                self._stderr = (self._stderr + chunk)[-_STDERR_TAIL:]
        except (OSError, ValueError):
            pass

    def _write(self):
        while self.process.poll() is None:
            try:
                data = self._outbox.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self.process.stdin.write(data)
                self.process.stdin.flush()
            except (OSError, ValueError):
                break

    def _wait(self):
        code = self.process.wait()
        self._signal(signal.SIGKILL)  # stragglers still in the group
        self._reader.join(2)
        self._errors.join(1)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        self._on_exit(self._reason or f"Agent 进程已退出（退出码 {code}）。",
                      self._stderr.decode("utf-8", "replace"))
