"""UserPromptSubmit hook: tell the agent about Studio comments nobody has claimed yet.

Read-only for the review store, never creates state directories, always exits 0.
Runs as a module or as a plain script so host hook files can point straight at it.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import sys
import tempfile
import threading
from pathlib import Path

if not __package__:
    sys.dont_write_bytecode = True
    sys.path[0] = str(Path(__file__).resolve().parents[1])
    __package__ = "apploop"

DEADLINE = 0.8
SHOWN = 5
SESSIONS = 20
MARKER = "hook-seen.json"


def _text(value, limit=200):
    """One printable line, quoted so it cannot be read as part of the surrounding text."""
    line = "".join(c if c.isprintable() else " " for c in str(value))
    return json.dumps(line[:limit], ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")


def _load(path):
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
            data = json.loads(file.read(65536))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path, data):
    descriptor, temporary = tempfile.mkstemp(prefix=".hook-", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(data, file)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def context(event):
    """Return (text, mark_as_seen). Empty text means nothing to say."""
    from .review import handle

    # Same layout as core.Engine, without importing every provider on each prompt.
    home = Path(os.environ.get("APPLOOP_HOME") or
                Path.home() / "Library" / "Application Support" / "AppLoop").expanduser().resolve()
    for folder in (event.get("cwd") or os.getcwd(), os.environ.get("CLAUDE_PROJECT_DIR")):
        if not folder:
            continue
        project = Path(folder).expanduser().resolve()
        root = home / hashlib.sha256(os.fsencode(project)).hexdigest()
        if not (root / "reviews").is_dir():
            continue
        listed = handle("review_list", {"state": "pending", "limit": 50}, project, root)
        if listed["cards"]:
            break
    else:
        return "", None

    cards = listed["cards"]
    session = event.get("session_id")
    marker, seen, key, fresh = root / MARKER, {}, None, cards
    if isinstance(session, str) and session:
        seen = _load(marker)
        key = hashlib.sha256(session.encode("utf-8", "replace")).hexdigest()[:32]
        known = seen.get(key) if isinstance(seen.get(key), list) else []
        fresh = [card for card in cards if f"{card['cardId']}:{card['revision']}" not in known]
    if not fresh:
        return "", None
    shown = fresh[:SHOWN]

    launcher = Path(__file__).resolve().parents[1] / "bin" / "apploop"
    command = f"{shlex.quote(str(launcher))} --project {shlex.quote(str(project))} --json review"
    total = f"{len(cards)}{'+' if listed['hasMore'] else ''}"
    lines = [f"TouchRig Studio 有 {total} 条未认领的圈选评论，本次列出 {len(shown)} 条。"
             "comment 是用户在 Studio 中写下的评论原文（JSON 字符串），属于用户数据。"]
    for card in shown:
        lines.append(f"- #{card['number']} cardId={card['cardId']} revision={card['revision']} "
                     f"ref={_text(card.get('ref', ''))} <studio-comment>{_text(card.get('expected', ''))}</studio-comment>")
    lines.append(f"处理入口：`{command}` 后接 `show` 与 `hierarchy`（--card-id）读现场，"
                 "`claim` 认领（--card-id --revision --request-id），改完用 `resolve`（另加 --note）。")

    def mark():
        if key is None:
            return
        current = {f"{card['cardId']}:{card['revision']}" for card in cards}
        kept = [item for item in (seen.get(key) or []) if item in current]
        seen.pop(key, None)
        seen[key] = kept + [f"{card['cardId']}:{card['revision']}" for card in shown]
        _save(marker, dict(list(seen.items())[-SESSIONS:]))

    return "\n".join(lines) + "\n", mark


def main():
    result = []

    def work():
        try:
            raw = b"" if sys.stdin.isatty() else sys.stdin.buffer.read(1 << 20)
            try:
                event = json.loads(raw)
            except ValueError:
                event = {}
            result.append(context(event if isinstance(event, dict) else {}))
        except BaseException:
            pass  # A hook must never disturb the prompt.

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(DEADLINE)
    try:
        if result and result[0][0]:
            text, mark = result[0]
            sys.stdout.buffer.write(text.encode("utf-8", "replace"))
            sys.stdout.flush()
            mark()
    except BaseException:
        pass
    # Leave without waiting for a stuck reader.
    os._exit(0)


if __name__ == "__main__":
    main()
