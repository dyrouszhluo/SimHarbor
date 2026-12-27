"""Check the real Cutleaf workflow via the same loopback API used by the browser."""

import hashlib

from .common import encode
from .errors import Failure, require


class MovieDigest:
    """Hash the full transfer without writing a copy or accumulating a video in memory."""

    def __init__(self):
        self.digest = hashlib.sha256()
        self.size = 0

    def write(self, block):
        if not self.size and block[4:8] != b"ftyp":
            raise Failure("INVALID_MOVIE", "The gateway response was not a Cutleaf MP4.", 1)
        self.size += len(block)
        self.digest.update(block)
        return len(block)


def local(client, op, **args):
    return client._request("POST", "/local/action", encode({"op": op, "args": args}).encode())


def check_stream(client, platform, observations=None):
    if platform == "ios":
        stream = client.call("touchrig.stream", {"operation": "snapshot"})
        expected = {"parts": 2, "speedPercent": 200, "square": 1, "mono": 1, "exports": 1}
    else:
        stream = client.call("android.touchrig.stream.snapshot")
        expected = {"clips": 2, "filter": "Mono"}
    expected["durationMs"] = 3750
    storage = (stream.get("snapshot") or {}).get("storage", {})
    if not stream.get("connected") or stream.get("gap") or stream.get("freshness") != "fresh":
        raise Failure("STREAM_UNAVAILABLE", "A fresh TouchRig snapshot is required.", 3)
    if not all(storage.get(k) == v for k, v in expected.items()):
        raise Failure("EDIT_STATE_CHANGED", "Current editor state does not match the exported edit.", 1)
    if observations is not None:
        observations[platform] = {"seq": stream["seq"], "storage": {k: storage[k] for k in expected}}
    return {"fresh": True, "matchesEdit": True, "seq": stream["seq"]}


def check_inspection(client, platform):
    """Exercise the real SDK over the gateway. Keep data from files, notifications and requests out of the report."""
    operation = "touchrig.inspect" if platform == "ios" else "android.touchrig.inspect"
    fields = {
        "process": ("memory", dict),
        "screen": ("size", list),
        "storage": ("files", list),
        "database": ("databases", list),
        "network": ("enabled", bool),
        "push": ("received", list),
    }
    checks = {}
    for kind, (key, field_type) in fields.items():
        data = client.call(operation, {"kind": kind})
        if not isinstance(data, dict) or not isinstance(data.get(key), field_type):
            raise Failure("INSPECTION_MISSING", f"Missing {platform} {kind} evidence.", 1)
        checks[kind] = True
    return checks


def verify(client, *, android, transfer=False, inspect=False, observations=None, before_ios_import=None):
    require(android or not transfer, "both platforms for --transfer")
    targets = ("ios", "android") if android else ("ios",)
    report = local(client, "acceptance.run")
    # Never turn a failed UI wait into a pass based on a file that appeared later.
    if report["phase"] != "verified":
        return report
    require(set(report["platforms"]) == set(targets), "expected Cutleaf targets")
    try:
        for platform in targets:
            entry = report["platforms"][platform]
            require(entry["phase"] == "verified" and entry["passed"], "verified media")
            entry["touchrig"] = check_stream(client, platform, observations)
            if inspect:
                entry["touchrig"]["inspection"] = check_inspection(client, platform)
            movie = MovieDigest()
            client._request("GET", f"/local/{platform}.mp4", stream=movie)
            if not movie.size or movie.digest.hexdigest() != entry["sha256"]:
                raise Failure("DOCUMENT_CHANGED", "Downloaded bytes differ from the verified export.", 1)
            entry["download"] = {"verified": True, "bytes": movie.size}
        if transfer:
            for platform in targets:
                item = report["platforms"][platform]
                args = {"platform": platform, "sha256": item["sha256"]}
                expected = "android" if platform == "ios" else "ios"
                if expected == "ios" and before_ios_import:
                    before_ios_import()
                first = local(client, "movie.transfer", **args)
                second = local(client, "movie.transfer", **args)
                if first.get("destination") != expected or second != {**first, "replayed": True}:
                    raise Failure("RECEIPT_MISMATCH", "Could not confirm the import receipt.", 1)
                item["transfer"] = {"destination": expected, "replayVerified": True}
    except Failure as exc:
        report.update(phase="failed" if exc.exit_code == 1 else "blocked", platform=platform, error=exc.code)
    return report
