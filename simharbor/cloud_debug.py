"""Debugger observations on disposable, operator-owned apps. No expression evaluation."""

import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from .errors import Failure

DEPTH = 24
PRIVATE = re.compile(r"pass(?:word|code)|token|secret|credential|auth|cookie|api_?key|0x[0-9a-f]+", re.I)
SOURCE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}\.(?:swift|mm?|cpp|c|java|kt|ets|ts)")


def _frame(name, file, line):
    # Keep a function identifier only. LLDB may include arguments and a qualified type.
    symbol = name.partition("(")[0].rsplit(".", 1)[-1]
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]{0,95}", symbol) or PRIVATE.search(symbol):
        symbol = "unknown"
    result = {"name": symbol}
    if SOURCE.fullmatch(file) and not PRIVATE.search(file):
        result["file"] = file
        if type(line) is int and 1 <= line <= 10**7:
            result["line"] = line
    return result


def _evidence(backend, threads, frames, variables):
    if not (
        1 <= threads <= 65535 and 1 <= len(frames) <= DEPTH and (variables is None or 0 <= variables <= 65535)
    ):
        raise Failure("DEBUG_MISMATCH", "Invalid debugger observation.", 3)
    return {
        "backend": backend,
        "state": "stopped",
        "threads": threads,
        "frames": frames,
        "variables": variables,
        "resumed": True,
        "detached": True,
    }


def _line(source, marker):
    lines = source.read_text(encoding="utf-8").splitlines()
    hits = [number for number, text in enumerate(lines, 1) if marker in text]
    if len(hits) != 1:
        raise Failure("NO_LINE", "The stock split breakpoint has moved.", 3)
    return hits[0]


def _ios_split(session, debug):
    from .workspace import workspace

    source = "Sources/Editor.swift"
    line = _line(workspace(session.state()) / source, "guard min(cut - current.start, current.end - cut)")
    debug("attach", breakpoints=[{"path": source, "line": line}])
    try:
        session.call("ui.tap", {"target": "tool.split"})
    except Failure as exc:
        if exc.code != "DEBUGGER_STOPPED":
            raise
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = debug("status")
        if status["state"] == "stopped":
            return status, line
        time.sleep(0.1)
    raise Failure("NOT_HIT", "The split did not hit the editor breakpoint.", 1)


def ios(session, *, split=False):
    def debug(action, **params):
        try:
            return session.call("debug", {"action": action, "params": params})
        except Failure as exc:
            if exc.code == "DEBUGGER_TIMEOUT":
                raise Failure(exc.code, f"LLDB timed out during {action}.", 3, debugAction=action) from None
            raise

    if debug("status")["state"] != "detached":
        raise Failure("DEBUGGER_ATTACHED", "Expected a fresh native worker.", 3)
    try:
        if split:
            stopped, line = _ios_split(session, debug)
        else:
            stopped = debug("attach", stopOnEntry=True)
        stop = stopped.get("stopId")
        if stopped["state"] != "stopped" or not stop:
            raise Failure("DEBUG_MISMATCH", "LLDB did not confirm a stop.", 3)
        try:
            threads = debug("threads", stopId=stop)["threads"]
            stack = debug("stack", stopId=stop, levels=DEPTH)["frames"]
            frames = [_frame(f["name"], Path(f.get("path", "")).name, f.get("line")) for f in stack]
            if not frames:
                raise Failure("DEBUG_MISMATCH", "LLDB returned no frames.", 3)
            if split and (frames[0].get("file") != "Editor.swift" or frames[0].get("line") != line):
                raise Failure("DEBUG_MISMATCH", "LLDB did not stop at the split calculation.", 1)
            index = next((i for i, frame in enumerate(frames) if "file" in frame), 0)
            scopes = debug("scopes", stopId=stop, frameId=stack[index]["id"])["scopes"]
            variables = None
            if scopes:
                ref = scopes[0]["variablesReference"]
                variables = len(debug("variables", stopId=stop, variablesReference=ref, count=32)["variables"])
        finally:
            resumed = debug("continue", stopId=stop)
        if split and resumed["state"] == "running":
            # A DAP continue reply can precede completion of the breakpoint
            # instruction. Observe the edit on the app's main thread before
            # asking LLDB to disconnect. Never send a second tap or continue.
            # Use the full runtime.wait budget for the first app heartbeat
            # under debugger load. The wait is a read, not another split.
            ack = session.call("runtime.wait", {"where": {"storage.parts": 2}, "timeoutMs": 30000})
            if ack.get("matched") is not True or ack.get("observed") != {"storage.parts": 2}:
                raise Failure("DEBUG_MISMATCH", "The running app did not confirm the split.", 1)
    finally:
        detached = debug("detach")
    if (
        resumed["state"] != "running"
        or detached["state"] != "detached"
        or session.call("app.status")["state"] != "running"
    ):
        raise Failure("DEBUG_MISMATCH", "Cannot confirm release of the running app.", 3)
    return _evidence("lldb-dap", len(threads), frames, variables)


def android_split(device):
    from . import android_debug

    file = Path(device.state["project"]) / "app/src/main/java/dev/simharbor/cutleaf/Project.java"
    line = _line(file, "next.set(selected, new Clip(clip.source, clip.in, cut))")
    target = "dev.simharbor.cutleaf.Project"
    data = android_debug.debug(device, f"{target}:{line}", "tool_split")
    if (
        not data["hit"]
        or data["frames"][0]["method"] != "split"
        or not data["forwardRemoved"]
        or not data["resumed"]
        or android_debug.identity(device)[0] != str(data["pid"])
    ):
        raise Failure("DEBUG_MISMATCH", "JDI split observation or cleanup failed.", 1)
    frames = [
        _frame(row["method"], file.name if row["class"] == target else "", row["line"])
        for row in data["frames"][:DEPTH]
    ]
    # JDI suspends just the event thread. Only the count of numeric locals is public.
    return {**_evidence("jdi-jdwp", 1, frames, len(data["numbers"])), "forwardRemoved": True}


# Compile only these fixed worker sources, outside the materialized app. Reuse
# AndroidBreakpoint's loopback connector. No target expression or object reads.
_PROBE = r"""
import com.sun.jdi.AbsentInformationException;
import com.sun.jdi.ThreadReference;

class StackProbe {
    static void inspect(ThreadReference thread, String app, int depth) throws Exception {
        if (!thread.isSuspended()) throw new IllegalStateException();
        var frames = thread.frames(0, Math.min(depth, thread.frameCount()));
        int variables = -1;
        boolean appLocals = false;
        for (var frame : frames) {
            var location = frame.location();
            String method = location.method().name();
            if (!method.matches("[A-Za-z_][A-Za-z0-9_$]{0,95}")) method = "unknown";
            String file = "";
            try {
                if (location.declaringType().name().startsWith(app + ".")) {
                    String source = location.sourceName();
                    if (source.matches("[A-Za-z_][A-Za-z0-9_-]{0,63}\\.(java|kt)")) file = source;
                }
            } catch (AbsentInformationException ignored) {}
            System.out.println(method + "\t" + file + "\t" + location.lineNumber());
            if (!appLocals && (variables < 0 || !file.isEmpty()) && !location.method().isNative()) {
                try {
                    variables = frame.visibleVariables().size();
                    appLocals = !file.isEmpty();
                } catch (AbsentInformationException ignored) {}
            }
        }
        System.out.println(variables);
    }

    public static void main(String[] args) throws Exception {
        var vm = AndroidBreakpoint.attach(args[0]);
        try {
            var threads = vm.allThreads();
            var main = threads.stream().filter(t -> t.name().equals("main")).findFirst().orElseThrow();
            if (main.isSuspended()) throw new IllegalStateException();
            System.out.println(threads.size());
            main.suspend();
            try {
                inspect(main, args[1], Integer.parseInt(args[2]));
            } finally {
                main.resume();
            }
            if (main.isSuspended()) throw new IllegalStateException();
        } finally {
            vm.dispose();
        }
        System.out.println("DETACHED");
    }
}
"""


def _jdi(device, binding):
    from . import android_debug

    env = {k: os.environ[k] for k in ("HOME", "TMPDIR", "PATH", "LANG") if k in os.environ}
    with tempfile.TemporaryDirectory(prefix="simharbor-jdi-") as directory:
        source = Path(directory) / "StackProbe.java"
        source.write_text(_PROBE, encoding="ascii")

        def run(tool, *args):
            return subprocess.run(
                [device.paths["jdk"] / "bin" / tool, "--add-modules", "jdk.jdi", *args],
                cwd=directory,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=True,
            ).stdout

        run("javac", "-proc:none", "-d", ".", android_debug.HELPER, source)
        with android_debug.forward(device, binding[0]) as port:
            if android_debug.identity(device) != binding:
                raise Failure("PROCESS_CHANGED", "Application restarted before debugging.", 3)
            return run(
                "java", "-Djava.awt.headless=true", "StackProbe", port, device.state["package"], str(DEPTH)
            )


def android(device):
    from . import android_debug

    binding = android_debug.identity(device)
    try:
        output = _jdi(device, binding)
        threads, *rows, variables, status = output.decode("ascii").splitlines()
        if status != "DETACHED" or not 1 <= len(rows) <= DEPTH:
            raise ValueError()
        frames = []
        for row in rows:
            name, file, line = row.split("\t")
            frames.append(_frame(name, file, int(line)))
        result = _evidence("jdi-jdwp", int(threads), frames, None if variables == "-1" else int(variables))
    except subprocess.TimeoutExpired:
        raise Failure("DEBUG_TIMEOUT", "JDI exceeded the observation deadline.", 3) from None
    except (ValueError, OSError, subprocess.SubprocessError):
        raise Failure("JDI_FAILED", "Cannot confirm JDI observation and release.", 3) from None
    if android_debug.identity(device) != binding:
        raise Failure("PROCESS_CHANGED", "Application restarted while debugging.", 3)
    return {**result, "forwardRemoved": True}
