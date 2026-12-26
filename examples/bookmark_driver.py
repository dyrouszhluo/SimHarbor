"""Deterministic protocol fixture. Replace this program with any JSONL model adapter."""

import json
import sys


def decide(message, inspected):
    context = message["context"]
    if context["phase"] in ("baseline", "edited"):
        return {"op": "agent.verify"}
    previous = message.get("previous") or {}
    if previous.get("error"):
        return {"stop": "driver received an error"}
    last = context.get("last", {}).get("failure", {})
    if last.get("code") != "ASSERTION_FAILED" or last.get("step") != 6:
        return {"stop": "unsupported failure"}
    if previous.get("op") == "agent.read":
        file = previous["data"]
        inspected.add(file["path"])
        before = 'UserDefaults.standard.set(false, forKey: "saved")'
        if file["text"].count(before) == 1:
            return {
                "op": "agent.patch",
                "args": {
                    "path": file["path"],
                    "revision": file["revision"],
                    "before": before,
                    "after": 'UserDefaults.standard.set(value, forKey: "saved")',
                },
            }
    prioritized = [lesson["path"] for lesson in context["lessons"]]
    for path in prioritized + context["editable"]:
        if path not in inspected:
            return {"op": "agent.read", "args": {"path": path}}
    return {"stop": "no matching defect found"}


if __name__ == "__main__":
    inspected = set()
    for line in sys.stdin:
        print(json.dumps(decide(json.loads(line), inspected)), flush=True)
