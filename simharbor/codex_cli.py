"""Optional one-shot natural-language control. No SDK, shell tools, project access or global registration."""

import shutil
import tempfile
import time
import uuid
from pathlib import Path

from .common import encode, parse_json, run
from .errors import Failure, require

MODEL = "gpt-6.3-astra"
IOS = {"build": "build", "run": "run", "test": "test", "verify": "agent.verify", "launch": "app.launch"}
ANDROID = {k: k for k in IOS}
DISABLED = ("apps", "plugins", "hooks", "shell_tool", "unified_exec", "image_generation", "multi_agent_v2")


def plan(text, platform="ios"):
    require(type(text) is str and 1 <= len(text.strip()) <= 600 and "\x00" not in text, "short instruction")
    require(platform in ("ios", "android"), "platform")
    if not shutil.which("codex"):
        raise Failure("CLI_MISSING", "Install the Codex CLI or use the native controls.", 3)
    choices = list(IOS if platform == "ios" else ANDROID)
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["op"],
        "properties": {"op": {"type": "string", "enum": choices + ["unsupported"]}},
    }
    prompt = (
        f"Translate the user's {platform} sandbox request into exactly one operation from {choices}. "
        "build means compile only, run means build+install+launch, launch means relaunch an existing app, "
        "test means run the test target, verify means replay the assigned acceptance scenarios. "
        "Return unsupported for other requests, multiple operations, or a different platform. "
        "Do not use tools or claim execution. User text as JSON:\n" + encode(text)
    )
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="harbor-instruction-") as directory:
        schema_path = Path(directory) / "schema.json"
        schema_path.write_text(encode(schema))
        argv = [
            "codex",
            "exec",
            "--model",
            MODEL,
            "--json",
            "--ephemeral",
            "--sandbox",
            "read-only",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--no-subagents",
            "--no-read-memories",
            "--web-search",
            "disabled",
            "--color",
            "never",
            "--reasoning-summary",
            "none",
            *(word for feature in DISABLED for word in ("--disable", feature)),
            "--output-schema",
            schema_path,
            "-",
        ]
        output = run(argv, cwd=directory, stdin=prompt.encode(), timeout=120, check=False)
    if not output:
        raise Failure(
            "CLI_UNAVAILABLE",
            "Codex CLI failed. Check codex login status, CLI version, network and Astra access. Nothing was run.",
            3,
        )
    verdicts = []
    completed = False
    try:
        for line in output.splitlines():
            event = parse_json(line)
            if event["type"] == "turn.completed":
                completed = True
            elif event["type"] == "item.completed" and event["item"]["type"] == "agent_message":
                verdicts.append(parse_json(event["item"]["text"]))
            elif event["type"] == "turn.failed":
                raise ValueError
        if not completed or len(verdicts) != 1 or set(verdicts[0]) != {"op"}:
            raise ValueError
        op = verdicts[0]["op"]
        if op == "unsupported":
            raise Failure("UNSUPPORTED_REQUEST", "Ask to build, run, relaunch, test or verify one device.", 2)
        if op not in choices:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise Failure("CLI_OUTPUT", "No single supported command was returned. No action taken.", 4) from None
    return {
        "platform": platform,
        "op": op,
        "model": MODEL,
        "durationMs": round(1000 * (time.monotonic() - started)),
    }


def execute(session, text, request_id=None):
    session.state()
    plan_data = plan(text)
    key = request_id or uuid.uuid4().hex
    operation = IOS[plan_data["op"]]
    result = session.call(operation, {}, key)
    return {**plan_data, "requestId": key, "operation": operation, "result": result}
