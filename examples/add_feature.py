"""A deterministic Python client for Tasks/feature.json in a fresh 'harbor new' counter."""

import argparse
import json
import sys
import uuid

from simharbor.client import Client

BUTTON = """import SwiftUI

struct SubtractButton: View {
    @ObservedObject var counter: Counter

    var body: some View {
        Button("Subtract one") { counter.set(max(0, counter.value - 1)) }
            .buttonStyle(.bordered)
            .accessibilityIdentifier("count.subtract")
    }
}
"""


def steps(context):
    if context["name"] != "undo":
        raise ValueError("Expected the counter feature task.")
    if context["phase"] == "baseline":
        context = yield {"op": "agent.verify"}
    failure = context.get("last", {}).get("failure", {})
    if context["phase"] != "failed" or failure.get("expected", {}).get("target") != "count.subtract":
        raise ValueError("Expected an unsatisfied count.subtract assertion.")
    file = yield {"op": "agent.read", "args": {"path": "Sources/App.swift"}}
    anchor = "                Button(action: counter.increment) {"
    if file["text"].count(anchor) != 1:
        raise ValueError("The generated counter no longer matches the fixture.")
    yield {"op": "agent.create", "args": {"path": "Sources/SubtractButton.swift", "text": BUTTON}}
    yield {
        "op": "agent.patch",
        "args": {
            "path": file["path"],
            "revision": file["revision"],
            "before": anchor,
            "after": "                SubtractButton(counter: counter)\n" + anchor,
        },
    }
    return (yield {"op": "agent.verify"})


def implement(client):
    decisions = steps(client.call("agent.context"))
    data = None
    while True:
        try:
            decision = decisions.send(data)
        except StopIteration as result:
            return result.value
        data = client.call(decision["op"], decision.get("args", {}), uuid.uuid4().hex)


def drive():
    decisions = None
    for line in sys.stdin:
        message = json.loads(line)
        previous = message["previous"] or {}
        try:
            if "error" in previous:
                raise ValueError("previous operation failed")
            if decisions is None:
                decisions = steps(message["context"])
            data = message["context"] if previous.get("op") == "agent.verify" else previous.get("data")
            decision = decisions.send(data)
        except (ValueError, StopIteration):
            print(json.dumps({"stop": "Feature fixture could not proceed."}), flush=True)
            return
        print(json.dumps(decision), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jsonl", action="store_true", help="drive a local loop over stdin/stdout")
    if parser.parse_args().jsonl:
        drive()
        raise SystemExit(0)
    result = implement(Client())
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["phase"] == "verified" else 1)
