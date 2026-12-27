"""Wire-format tests, independent of native encoders and live device state."""

import json
import unittest
from unittest.mock import patch

from simharbor import animation, ios_watch, watch_format
from simharbor.errors import Failure
from vendor.touchrig.apploop import motion

KEY = "b" * 32
NAME = "card"
VALUE = [50, 70, 20, 30, 1, 0]
GOAL = [50, 100, 20, 30, 1, 0]
REGION = [0.25, 0, 0.75, 1]


def flat(n=61):
    rows = [{"i": i, "t": 7 * i} for i in range(n)]
    for i, row in enumerate(rows):
        if i == 0 or i % 30 == 29:
            row.update(full=True, nodes={NAME: VALUE}, goals={NAME: GOAL})
    return {
        "version": 2,
        "recordingId": KEY,
        "reason": "stopped",
        "targets": [NAME],
        "region": REGION,
        "frames": rows,
    }


def decode(obj, platform="harmony"):
    return animation.decode(json.dumps(obj).encode(), KEY, platform)


def layer(n=1, parent=None):
    return {"n": n, "p": parent, "c": "Card", "m": {"pos": [50, 70], "bounds": [0, 0, 20, 30]}, "q": {}}


def ios(n=61):
    header = {
        "type": "header",
        "recordingId": KEY,
        "version": 2,
        "unit": "pt",
        "targets": [NAME],
        "scale": 2,
        "screen": [100, 200],
        "durationMs": 15000,
        "region": REGION,
    }
    rows = [{"type": "frame", "i": i, "t": 7 * i} for i in range(n)]
    for i, row in enumerate(rows):
        if i == 0 or i % 30 == 29:
            row.update(full=True, add=[dict(layer(), target=0)])
    end = {
        "type": "end",
        "t": rows[-1]["t"],
        "samples": n,
        "changedFrames": 1,
        "reason": "stopped",
        "maxSampleMs": 1,
        "meanSampleMs": 1,
    }
    return [header, *rows, end]


def wire(rows):
    return b"".join(json.dumps(row).encode() + b"\n" for row in rows)


class FlatTests(unittest.TestCase):
    def test_android_traversal_phase_is_opt_in_and_preserved_in_the_source(self):
        self.assertEqual(decode(flat(), "android").header["source"], "OnPreDraw")
        after = {**flat(), "phase": "afterTraversal"}
        self.assertEqual(decode(after, "android").header["source"], "UIThread.afterTraversal")
        for bad in ("composited", None, True, "OnPreDraw"):
            with self.assertRaises(Failure):
                decode({**after, "phase": bad}, "android")
        with self.assertRaises(Failure):
            decode(after, "harmony")

    def test_idle_goals_removal_and_reentry(self):
        obj = flat()
        rows = obj["frames"]
        rows[2].update(nodes={NAME: GOAL}, missed=2)
        rows[3]["remove"] = [NAME]
        rows[5].update(nodes={NAME: VALUE}, goals={NAME: GOAL})
        rows[29].update(nodes={}, goals={}, remove=[NAME])
        rows[30]["nodes"] = {NAME: VALUE}
        for platform in ("android", "harmony"):
            rec = decode(obj, platform)
            self.assertEqual(rec.header["region"], REGION)
            self.assertEqual(rec.times, list(range(0, 427, 7)))
            self.assertEqual(rec.points[2][-1], 2)
            series = rec._series[1]
            self.assertEqual(series[1][1]["y"], 100)
            self.assertIsNone(series[2][1])  # An updated node clears its previous goal.
            self.assertEqual(series[2][2]["y"], 100)
            for i in (3, 4, 29):
                self.assertEqual(series[i], (i, None, None))
            self.assertEqual(series[5][1]["y"], 100)
            self.assertEqual(series[30][2]["y"], 70)
            self.assertIsNone(series[58][1])
            self.assertEqual(series[59][1]["y"], 100)
        segment = list(watch_format.expand(rows[:59], {NAME}, start=29))
        self.assertEqual(segment[0]["nodes"], {})
        self.assertEqual(segment[-1]["nodes"], {NAME: VALUE})

    def test_delta_and_checkpoint_integrity(self):
        for i, fields in [
            (0, {"full": 1}),
            (29, {"full": False}),
            (59, {"remove": [NAME]}),
            (1, {"full": False}),
            (1, {"i": True}),
            (1, {"i": 0}),
            (1, {"i": 3}),
            (2, {"t": 1}),
            (2, {"t": float("inf")}),
            (2, {"t": 60001}),
            (1, {"missed": True}),
            (1, {"missed": -1}),
            (1, {"missed": 10001}),
            (1, {"goals": {NAME: GOAL}}),
            (1, {"nodes": {"other": VALUE}}),
            (1, {"remove": ["other"]}),
            (1, {"remove": [NAME, NAME]}),
            (1, {"remove": [NAME], "nodes": {NAME: VALUE}}),
            (1, {"hold": 5}),
        ]:
            obj = flat()
            obj["frames"][i].update(fields)
            with self.subTest(i=i, fields=fields), self.assertRaises(Failure):
                decode(obj)
        for i, field in [(0, "nodes"), (29, "full"), (59, "full")]:
            obj = flat()
            del obj["frames"][i][field]
            with self.subTest(i=i, field=field), self.assertRaises(Failure):
                decode(obj)
        obj = flat()
        obj["frames"][29].update(nodes={}, goals={})
        with self.assertRaises(Failure):
            decode(obj)  # A checkpoint must report departures too.
        obj = flat()
        for row in obj["frames"][1:3]:
            row["remove"] = [NAME]
        with self.assertRaises(Failure):
            decode(obj)

    def test_limits_and_numeric_channels(self):
        for channel, bad in [(0, float("nan")), (0, 1e8), (2, -1), (3, False), (4, 1.1), (5, float("-inf"))]:
            for field in ("goals", "nodes"):
                obj = flat(1)
                coords = VALUE.copy()
                coords[channel] = bad
                obj["frames"][0][field] = {NAME: coords}
                with self.subTest(field=field, bad=bad), self.assertRaises(Failure):
                    decode(obj)
        for obj in (flat(0), flat(2001), dict(flat(1), targets=[NAME] * 2)):
            with self.assertRaises(Failure):
                decode(obj)
        with self.assertRaises(Failure):
            animation.decode(b" " * (animation.LIMIT + 1), KEY, "android")
        with self.assertRaises(Failure):
            animation.decode(json.dumps(flat(1)).encode()[:-1], KEY, "harmony")

    def test_region_and_legacy(self):
        for region in (
            None,
            [],
            [-1, 0, 1, 1],
            [0, 0, 1, False],
            [0, 0, 1, 0],
            [0, 0.5, 1, 0.6],
            [0, 0, 1, float("nan")],
        ):
            with self.subTest(region=region), self.assertRaises(Failure):
                decode(dict(flat(1), region=region))
            stream = ios(1)
            stream[0]["region"] = region
            with self.assertRaises(motion.MotionError):
                ios_watch.load(wire(stream))
        obj = flat(1)
        del obj["region"]
        self.assertEqual(decode(obj).header["region"], [0, 0, 1, 1])
        obj.update(version=1, frames=[{"t": 0, "nodes": {NAME: VALUE}}])
        self.assertEqual(decode(obj, "android")._series[1][0][2]["y"], 70)


class LayerTests(unittest.TestCase):
    def test_checkpoint_resets_defaults_removes_subtree_and_reenters(self):
        rows = ios()
        rows[1]["add"].extend([layer(2, 1), layer(3, 2)])
        rows[2]["set"] = [{"n": 1, "m": {"opacity": 0.4}, "q": {"opacity": 0.25}}]
        rows[30]["remove"] = [2]
        rows[31]["add"] = [layer(4, 1)]
        rows[60]["add"].append(layer(4, 1))
        data = wire(rows)
        rec = ios_watch.load(data)
        self.assertEqual(rec.header["region"], REGION)
        self.assertEqual(rec.nodes[1].states[-2][1]["opacity"], 0.25)
        self.assertEqual(rec.nodes[1].states[-1][0]["opacity"], 1)
        self.assertEqual(rec.nodes[1].states[-1][1]["opacity"], 1)
        self.assertEqual(rec.nodes[2].removed, 29)
        self.assertEqual(rec.nodes[3].removed, 29)
        self.assertEqual(rec.nodes[4].added, 30)
        self.assertEqual(set(ios_watch.seek(data, 29).nodes), {1})
        self.assertEqual(set(ios_watch.seek(data, 30).nodes), {1, 4})

    def test_seek_parses_header_checkpoint_and_at_most_29_deltas(self):
        data = wire(ios(2000))
        for i, first in [(0, 0), (28, 0), (29, 29), (58, 29), (59, 59), (88, 59), (1999, 1979)]:
            with self.subTest(index=i), patch.object(motion, "_parse", wraps=motion._parse) as parse:
                rec = ios_watch.seek(data, i)
                self.assertEqual(parse.call_count, 2 + i - first)
                self.assertLessEqual(parse.call_count, 31)
                self.assertEqual(rec.times, [j * 7 for j in range(first, i + 1)])
        for index in (-1, True, 2000):
            with self.assertRaises(motion.MotionError):
                ios_watch.seek(data, index)

    def test_bad_frames_rejected_by_load_and_local_seek(self):
        for i, fields in [
            (0, {"full": 1}),
            (1, {"i": False}),
            (2, {"i": 4}),
            (2, {"t": 1}),
            (2, {"t": float("nan")}),
            (1, {"late": -1}),
            (1, {"hold": 1}),
            (1, {"truncated": True}),
            (1, {"set": [{"n": 99}]}),
            (1, {"set": [{"n": 1, "m": {"pos": [0, 1e13]}}]}),
            (1, {"add": [dict(layer(2), target=1)]}),
            (1, {"remove": [2]}),
            (29, {"add": [layer(2, 42)]}),
            (29, {"set": []}),
            (29, {"remove": [1]}),
            (29, {"remove": [2, 2]}),
            (29, {"remove": [False]}),
            (59, {"full": False}),
        ]:
            rows = ios()
            rows[i + 1].update(fields)
            data = wire(rows)
            for read in (ios_watch.load, lambda data, i=i: ios_watch.seek(data, i)):
                with self.subTest(index=i, fields=fields, read=read), self.assertRaises(motion.MotionError):
                    read(data)
        for i, field in [(0, "add"), (29, "full"), (59, "full")]:
            rows = ios()
            del rows[i + 1][field]
            with self.assertRaises(motion.MotionError):
                ios_watch.load(wire(rows))

    def test_history_and_footer_integrity(self):
        for changes in [{"add": []}, {"add": [layer()]}, {"remove": [9]}]:
            rows = ios()
            rows[30].update(changes)
            with self.assertRaises(motion.MotionError):
                ios_watch.load(wire(rows))
        for fields in [{"samples": 60}, {"samples": 62}, {"changedFrames": 62}, {"t": 0}]:
            rows = ios()
            rows[-1].update(fields)
            with self.assertRaises(motion.MotionError):
                ios_watch.load(wire(rows))
        for data in (wire(ios(2001)), b" " * (motion.MAX_BYTES + 1), wire(ios()) + b"trailing"):
            with self.assertRaises(motion.MotionError):
                ios_watch.load(data)

    def test_partial_lines_are_not_committed_and_v1_holds_still_work(self):
        rows = ios(3)
        data = wire(rows[:-1])[:-1]
        self.assertEqual(ios_watch.load(data).samples, 2)
        with self.assertRaises(motion.MotionError):
            ios_watch.seek(data, 2)
        for cut in (1, 10):
            rec = ios_watch.load(wire(rows)[:-cut])
            self.assertEqual((rec.reason, rec.samples), ("interrupted", 3))
        rows[0]["version"] = 1
        del rows[0]["region"], rows[1]["full"], rows[2]
        rows[2]["hold"] = 7
        legacy = ios_watch.load(wire(rows))
        self.assertEqual(legacy.reason, "stopped")
        self.assertEqual(legacy.points[1], (1, 7, 0, True, 0))
