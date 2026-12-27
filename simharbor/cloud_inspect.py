"""Read-only Linux checks over a freshly materialized revision. Never evaluate workspace code."""

import hashlib

from .common import encode


def inspect(root, spec):
    rows = []
    for index, rule in enumerate(spec["checks"]):
        path = root / rule["path"]
        key = next((k for k in rule if k != "path"), "exists")
        ok = path.is_file() and path.resolve() == path
        if ok and key != "exists":
            body = path.read_bytes()
            if key == "sha256":
                ok = hashlib.sha256(body).hexdigest() == rule[key]
            else:
                ok = (rule[key].encode() in body) == (key == "contains")
        rows.append({"index": index, "path": rule["path"], "check": key, "passed": ok})
    # Even a plan without assertions exercises the pinned transfer and all of its checksums.
    matched = sum(item["passed"] for item in rows)
    result = {"phase": "completed" if matched == len(rows) else "failed", "checks": len(rows), "matched": matched}
    return result, {"report.json": encode({**result, "results": rows}).encode()}
