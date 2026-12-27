"""Combine a pinned iOS session with one opt-in Android console on the same Mac."""

import hashlib

from . import android_mcp, history
from .common import encode
from .contract import OPS, Operation, validate
from .errors import Failure, require


def android_operations(tools, touchrig):
    """Map the standalone Android MCP contract onto v1 using a single source of truth."""
    operations = {}
    aliases = {}
    for tool, desc in tools.items():
        if tool in ("android_discover", "android_screenshot"):
            continue
        action = touchrig.get(tool)
        name = "android.touchrig." + action if action else "android." + tool.removeprefix("android_")
        inputs = desc["inputSchema"]
        # Only one request key on v1. The adapter derives the SDK's fixed-width ID from that receipt.
        if "requestId" in inputs["properties"]:
            fields = {k: v for k, v in inputs["properties"].items() if k != "requestId"}
            inputs = {**inputs, "properties": fields}
        operations[name] = Operation(
            desc["description"],
            inputs,
            "touchrig" if action else "android",
            "debug" if action else "build",
            not desc["annotations"]["readOnlyHint"],
        )
        aliases[name] = tool
    return operations, aliases


def optional_operations():
    tools = android_mcp.definitions(apk_only=False, touchrig_enabled=True, read_only=False)
    return android_operations(*tools)[0]


class PairedSession:
    """The host fixes both targets. No API accepts a serial, project path or alternate worker."""

    def __init__(self, ios, console):
        require({"debug", "build"} <= ios.scopes, "paired session requires build and debug scopes")
        self.ios = ios
        self.name = ios.name
        self.scopes = ios.scopes
        self.android = android_mcp.Session(console, read_only=False)
        self.binding = hashlib.sha256(encode([console.identity, console.touchrig_enabled]).encode()).hexdigest()
        extra, self.aliases = android_operations(self.android.tools, self.android.touchrig)
        self.operations = {**OPS, **extra}

    def state(self):
        return self.ios.state()

    def frame(self):
        return self.ios.frame()

    def _describe(self, info, schemas):
        info["platforms"] = ["ios", "android"]
        info["plugins"]["android"] = {"touchrig": self.android.console.touchrig_enabled}
        for name in self.aliases:
            op = self.operations[name]
            info["capabilities"][name] = (
                {
                    "provider": op.provider,
                    "description": op.description,
                    "inputSchema": op.inputs,
                    "writes": op.writes,
                    "scope": op.scope,
                }
                if schemas
                else op.provider
            )
        return info

    def call(self, name, args=None, request_id=None):
        if name == "describe":
            return self._describe(self.ios.call(name, args, request_id), (args or {}).get("schemas", False))
        if type(name) is not str or name not in self.aliases:
            return self.ios.call(name, args, request_id)
        args = {} if args is None else args
        spec = self.operations[name]
        validate(args, spec.inputs)
        tool = self.aliases[name]

        def perform():
            self.state()
            params = args
            if request_id is not None and "requestId" in self.android.tools[tool]["inputSchema"]["properties"]:
                key = hashlib.sha256(encode([self.ios.identity, self.binding, request_id]).encode()).hexdigest()[
                    :32
                ]
                params = {**args, "requestId": key}
            response = android_mcp.invoke(self.android, tool, params)
            data = response["structuredContent"]
            if response["isError"] and "error" in data:
                error = dict(data["error"])
                code, message = error.pop("code"), error.pop("message")
                exit_code = 4 if error.get("written") == "unknown" else 2 if code == "INVALID_ARGUMENT" else 3
                raise Failure(code, message, exit_code, **error)
            return data

        if not spec.writes:
            return perform()
        # AndroidConsole owns the AVD lock. Never wait for a slow XCTest or LLDB
        # request on the other device just to write an Android receipt.
        return history.execute(self.state(), name, {"binding": self.binding, "args": args}, request_id, perform)
