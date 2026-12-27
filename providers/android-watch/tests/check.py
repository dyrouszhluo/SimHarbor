import json
import sys
from pathlib import Path


def read(name, reason="limit"):
    blob = Path(sys.argv[1], name + ".json").read_bytes()
    assert len(blob) <= 2 * 1024 * 1024
    record = json.loads(blob)
    assert record["version"] == 2 and record["reason"] == reason
    assert record["recordingId"] == "abcdef0123456789abcdef0123456789"
    assert record["startUptimeMs"] == 1000
    assert record["region"] == [0.25, 0.5, 0.75, 0.5]
    assert record.get("phase") == ("afterTraversal" if name == "late" else None)
    for i, frame in enumerate(record["frames"]):
        assert frame["i"] == i and frame["t"] == 10 * i
        if i == 0 or (i + 1) % 30 == 0:
            assert frame["full"] is True and "nodes" in frame
        else:
            assert "full" not in frame
    return record["frames"]


assert set(read("late", "stopped")[0]["nodes"]) == {"native", "replica"}
frames = read("delta", "stopped")
assert len(frames) == 61
assert [(f["i"], f["missed"]) for f in frames if "missed" in f] == [(10, 2)]
box = {"box": [1, 2, 3, 4, 0.5, 6]}
assert frames[0]["nodes"] == frames[4]["nodes"] == frames[7]["nodes"] == frames[30]["nodes"] == box
assert frames[2]["goals"] == frames[59]["goals"] == {"box": [5, 2, 3, 4, 0.5, 6]}
assert "goals" not in frames[4] and "goals" not in frames[60]
assert [f["i"] for f in frames if "remove" in f] == [5, 29]
assert frames[29]["nodes"] == {} and frames[29]["remove"] == ["box"]
assert all(set(frames[i]) == {"i", "t"} for i in (1, 3, 6, 8))
assert len(read("backlog")) == 32
assert len(read("count")) == 2000
assert 1 < len(read("bytes")) < 2000
print("Android Watch v2 host checks passed")
