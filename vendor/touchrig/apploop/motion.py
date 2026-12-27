"""Animation watch analysis: validate a recorded layer diff stream and query it.

The file is untrusted app output. Only local layer values are stored; screen
geometry is derived here, lazily, using Core Animation's row-vector matrices.
"""
from bisect import bisect_right
import json
import math
import re
import unicodedata

MAX_BYTES = 8 * 1024 * 1024
MAX_NODES = 1500
MAX_DEPTH = 100
MAX_SAMPLES = 2000
_OUTPUT_BYTES = 290 * 1024
_TEXT = 4096
_SHOWN = 200
_HEX = re.compile(r"[0-9a-f]{32}")
_IDENTITY = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
_SIZES = {"pos": 2, "z": 0, "bounds": 4, "anchor": 2, "anchorZ": 0, "transform": 16, "sub": 16,
          "opacity": 0, "hidden": None, "radius": 0}
_DEFAULTS = {"z": 0.0, "anchor": (0.5, 0.5), "anchorZ": 0.0, "transform": _IDENTITY,
             "sub": _IDENTITY, "opacity": 1.0, "hidden": False, "radius": 0.0}
_GEOMETRY = tuple(key for key in _SIZES if key != "radius")
_REASONS = ("stopped", "duration", "limit", "background")
CHANNELS = ("x", "y", "w", "h", "opacity", "rotation")
_HYSTERESIS = {"x": 0.5, "y": 0.5, "w": 0.5, "h": 0.5, "opacity": 0.02, "rotation": 0.5}
_MOVED = {"x": 0.05, "y": 0.05, "w": 0.05, "h": 0.05, "opacity": 0.002, "rotation": 0.05}
_FLAT = {"x": 0.02, "y": 0.02, "w": 0.02, "h": 0.02, "opacity": 0.0005, "rotation": 0.02}


class MotionError(ValueError):
    pass


# Validation

def _need(valid, message):
    if not valid:
        raise MotionError(message)


def _pairs(pairs):
    result = dict(pairs)
    _need(len(result) == len(pairs), "duplicate JSON key")
    return result


def _constant(_):
    raise MotionError("non-finite number")


def _int(text):
    _need(len(text) <= 32, "number too large")
    return int(text)


def _parse(line):
    return json.loads(line.decode("utf-8"), object_pairs_hook=_pairs,
                      parse_constant=_constant, parse_int=_int)


def _number(value, low=-1e12, high=1e12):
    _need(type(value) in (int, float) and low <= value <= high, "invalid number")
    return float(value)


def _integer(value, low=0, high=2**31):
    _need(type(value) is int and low <= value <= high, "invalid integer")
    return value


def _text(value, limit=_TEXT, low=1):
    _need(type(value) is str and low <= len(value) <= limit, "invalid text")
    _need(value.isprintable() or not any(
        unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in value), "control character in text")
    return value


def _shape(value, required, optional=()):
    _need(type(value) is dict and all(key in value for key in required)
          and all(key in required or key in optional for key in value), "unexpected or missing field")
    return value


def _values(raw, required=()):
    _need(type(raw) is dict and all(key in _SIZES for key in raw)
          and all(key in raw for key in required), "invalid layer values")
    result = {}
    for key, value in raw.items():
        size = _SIZES[key]
        if size is None:
            _need(type(value) is bool, "invalid hidden flag")
            result[key] = value
        elif size:
            _need(type(value) is list and len(value) == size, "invalid " + key)
            result[key] = tuple([_number(item) for item in value])
        else:
            result[key] = _number(value)
    return result


def _animations(raw):
    _need(type(raw) is list and len(raw) <= 16, "invalid animation list")
    result = []
    for item in raw:
        _shape(item, (), ("key", "type", "keyPath", "duration", "delay"))
        entry = {k: _text(item[k], 120, 0) for k in ("key", "type", "keyPath") if k in item}
        entry.update({k: _number(item[k]) for k in ("duration", "delay") if k in item})
        result.append(entry)
    return tuple(result)


class _Node:
    def __init__(self, nid, parent, cls, identifier, target, ctx, depth, line):
        self.nid, self.parent, self.cls, self.identifier = nid, parent, cls, identifier
        self.target, self.ctx, self.depth, self.added = target, ctx, depth, line
        self.removed = None
        self.lines, self.states, self.animations, self.children = [], [], [], []


class Recording:
    def __init__(self, header):
        self.header = header
        self.recording_id = header["recordingId"]
        self.targets = header["targets"]
        self.nodes = {}
        self.lines = []  # (i, t, late, hold, truncated)
        self.points = []  # (i, t, line, held, late)
        self.times = []
        self.footer = None
        self._series = {}
        self._memo = {}

    @property
    def reason(self):
        return self.footer["reason"] if self.footer else "interrupted"

    @property
    def end_ms(self):
        return self.footer["t"] if self.footer else (self.lines[-1][1] if self.lines else 0.0)

    @property
    def samples(self):
        return self.footer["samples"] if self.footer else (self.lines[-1][0] + 1 if self.lines else 0)


def _header(raw):
    _shape(raw, ("type", "version", "recordingId", "unit", "screen", "scale", "durationMs", "targets"))
    _need(raw["type"] == "header" and type(raw["version"]) is int and raw["version"] == 1
          and raw["unit"] == "pt", "unsupported header")
    _need(type(raw["recordingId"]) is str and _HEX.fullmatch(raw["recordingId"]), "invalid recordingId")
    _need(type(raw["screen"]) is list and len(raw["screen"]) == 2, "invalid screen")
    for side in raw["screen"]:
        _number(side, 0, 1e6)
    _number(raw["scale"], 0, 100)
    _integer(raw["durationMs"], 100, 15000)
    _need(type(raw["targets"]) is list and len(raw["targets"]) <= 8, "invalid targets")
    for target in raw["targets"]:
        _text(target, 256)
    return raw


def _frame(rec, raw, live):
    _shape(raw, ("type", "i", "t"), ("hold", "late", "add", "remove", "set", "truncated"))
    index = len(rec.lines)
    i, t = _integer(raw["i"], 0, MAX_SAMPLES - 1), _number(raw["t"], 0, 1e7)
    hold = None
    if index:
        last_i, last_t = rec.lines[-1][0], rec.lines[-1][1]
        _need(i > last_i and t >= last_t, "sample order is not monotonic")
        _need(("hold" in raw) == (i > last_i + 1), "hold does not match the skipped samples")
        if "hold" in raw:
            hold = _number(raw["hold"], last_t, t)
    else:
        _need(i == 0 and "hold" not in raw, "first sample must be index 0")
    late = _integer(raw["late"], 1) if "late" in raw else 0
    truncated = raw.get("truncated", False)
    _need(type(truncated) is bool, "invalid truncated flag")
    add, remove, changes = (raw.get(key, []) for key in ("add", "remove", "set"))
    _need(type(add) is list and type(remove) is list and type(changes) is list, "invalid frame lists")

    for nid in remove:
        _need(type(nid) is int and nid in live, "remove of an unknown node")
        stack = [nid]
        parent = rec.nodes[nid].parent
        if parent in live:
            live[parent].discard(nid)
        while stack:
            current = stack.pop()
            stack.extend(live.pop(current))
            rec.nodes[current].removed = index

    for item in add:
        _shape(item, ("n", "p", "c", "m", "q"), ("id", "target", "ctx", "a"))
        nid, parent = _integer(item["n"]), item["p"]
        _need(nid not in rec.nodes, "node id reused")
        _need(parent is None or type(parent) is int and parent in live, "unknown parent node")
        depth = 1 if parent is None else rec.nodes[parent].depth + 1
        _need(depth <= MAX_DEPTH, "layer tree too deep")
        _need(len(live) < MAX_NODES, "too many live nodes")
        target = item.get("target")
        if "target" in item:
            _integer(target, 0, len(rec.targets) - 1)
        _need(type(item.get("ctx", False)) is bool, "invalid ctx flag")
        node = _Node(nid, parent, _text(item["c"]), _text(item["id"], low=0) if "id" in item else None,
                     target, item.get("ctx", False), depth, index)
        model = dict(_DEFAULTS)
        model.update(_values(item["m"], ("pos", "bounds")))
        shown = None
        if item["q"] is not None:
            diff = _values(item["q"])
            shown = dict(model, **diff) if diff else model
        node.lines.append(index)
        node.states.append((model, shown))
        _see(node, _animations(item.get("a", [])), t)
        rec.nodes[nid] = node
        live[nid] = set()
        if parent is not None:
            live[parent].add(nid)
            rec.nodes[parent].children.append(nid)

    seen = set()
    for item in changes:
        _shape(item, ("n",), ("m", "q", "a"))
        nid = item["n"]
        _need(type(nid) is int and nid in live and nid not in seen, "change of an unknown node")
        seen.add(nid)
        node = rec.nodes[nid]
        model, shown = node.states[-1]
        if "m" in item:
            model = dict(model, **_values(item["m"]))
        if "q" in item:
            if item["q"] is None:
                shown = None
            else:
                required = _SIZES if shown is None else ()
                shown = dict(shown or {}, **_values(item["q"], required))
        if "m" in item or "q" in item:
            if node.lines[-1] == index:
                node.states[-1] = (model, shown)
            else:
                node.lines.append(index)
                node.states.append((model, shown))
        if "a" in item:
            _see(node, _animations(item["a"]), t)

    if hold is not None:
        rec.points.append((i - 1, hold, index - 1, True, 0))
    rec.points.append((i, t, index, False, late))
    rec.lines.append((i, t, late, hold, truncated))


def _see(node, animations, t):
    for entry in animations:
        if len(node.animations) >= 64:
            break
        if not any(entry == old for old, _ in node.animations):
            node.animations.append((entry, t))


def _footer(rec, raw):
    _shape(raw, ("type", "reason", "samples", "t", "changedFrames", "maxSampleMs", "meanSampleMs"))
    _need(raw["reason"] in _REASONS, "invalid end reason")
    samples = _integer(raw["samples"], rec.lines[-1][0] + 1 if rec.lines else 0, MAX_SAMPLES)
    _integer(raw["changedFrames"], 0, MAX_SAMPLES)
    t = _number(raw["t"], 0, 1e7)
    for key in ("maxSampleMs", "meanSampleMs"):
        _number(raw[key], 0, 1e7)
    if rec.lines:
        last_i, last_t = rec.lines[-1][0], rec.lines[-1][1]
        _need(t >= last_t, "end time precedes the last frame")
        if samples > last_i + 1:
            rec.points.append((samples - 1, t, len(rec.lines) - 1, True, 0))
    rec.footer = raw


def load(data):
    _need(isinstance(data, (bytes, bytearray)), "recording must be bytes")
    _need(len(data) <= MAX_BYTES, "recording exceeds 8 MiB")
    rows = bytes(data).split(b"\n")
    partial = rows.pop()
    rec, live = None, {}
    try:
        if partial:
            try:
                _parse(partial)
                rows.append(partial)
            except MotionError:
                raise
            except (ValueError, RecursionError):
                pass  # The writer was cut off mid-line.
        _need(rows, "recording has no complete header")
        for number, line in enumerate(rows, 1):
            try:
                raw = _parse(line)
                _need(type(raw) is dict, "line is not an object")
                if rec is None:
                    rec = Recording(_header(raw))
                    continue
                _need(rec.footer is None, "data after the end line")
                if raw.get("type") == "frame":
                    _frame(rec, raw, live)
                else:
                    _need(raw.get("type") == "end", "unknown line type")
                    _footer(rec, raw)
            except MotionError as error:
                raise MotionError("line %d: %s" % (number, error)) from None
            except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
                raise MotionError("line %d: malformed JSON or field" % number) from None
    except RecursionError:
        raise MotionError("malformed JSON nesting") from None
    rec.times = [point[1] for point in rec.points]
    return rec


# Geometry

_UNMOVED = list(_IDENTITY[:12])


def _multiply(a, b):
    if a[:12] == _UNMOVED:  # a is a pure translation, the common layer case
        x, y, z = a[12], a[13], a[14]
        return list(b[:12]) + [x * b[i] + y * b[4 + i] + z * b[8 + i] + b[12 + i] for i in range(4)]
    b0, b1, b2, b3, b4, b5, b6, b7, b8, b9, b10, b11, b12, b13, b14, b15 = b
    result = []
    for row in (0, 4, 8, 12):
        x, y, z, w = a[row:row + 4]
        result += (x * b0 + y * b4 + z * b8 + w * b12, x * b1 + y * b5 + z * b9 + w * b13,
                   x * b2 + y * b6 + z * b10 + w * b14, x * b3 + y * b7 + z * b11 + w * b15)
    return result


def _translate(m, x, y, z):
    """m * translate(x, y, z)"""
    result = list(m)
    for row in (0, 4, 8, 12):
        w = result[row + 3]
        result[row] += w * x
        result[row + 1] += w * y
        result[row + 2] += w * z
    return result


def _anchor(v):
    bx, by, w, h = v["bounds"]
    return bx + v["anchor"][0] * w, by + v["anchor"][1] * h, v["anchorZ"]


def _local(v):
    """translate(-anchor) * transform * translate(position)"""
    x, y, z = _anchor(v)
    m = list(v["transform"])
    for column in range(4):
        m[12 + column] -= x * m[column] + y * m[4 + column] + z * m[8 + column]
    return _translate(m, v["pos"][0], v["pos"][1], v["z"])


def _corners(m, bounds):
    bx, by, w, h = bounds
    result = []
    for x, y in ((bx, by), (bx + w, by), (bx, by + h), (bx + w, by + h)):
        d = x * m[3] + y * m[7] + m[15]
        if not d > 1e-9:
            return None
        result.append(((x * m[0] + y * m[4] + m[12]) / d, (x * m[1] + y * m[5] + m[13]) / d))
    return result


def _state(rec, node, line):
    if len(node.lines) == 1:
        return node.states[0]
    return node.states[bisect_right(node.lines, line) - 1]


def _world(rec, node, line, layer):
    """(own matrix, matrix for sublayers, inherited opacity) or None. layer: 0 model, 1 presentation.

    One entry per node is kept: shared ancestors cost nothing within a sample, and
    an unchanged chain costs no matrix work across samples.
    """
    key = (node.nid, layer)
    old = rec._memo.get(key)
    if old is not None and old[0] == line:
        return old[3]
    values = _state(rec, node, line)[layer]
    parent = None
    if values is not None and node.parent is not None:
        parent = _world(rec, rec.nodes[node.parent], line, layer)
        if parent is None:
            values = None
    if values is None:
        result = None
    elif old is not None and old[1] is values and old[2] is parent:
        result = old[3]
    else:
        matrix = _local(values)
        alpha = 0.0 if values["hidden"] else values["opacity"]
        if parent is not None:
            matrix = _multiply(matrix, parent[1])
            alpha *= parent[2]
        children = matrix
        if values["sub"] != _IDENTITY:
            x, y, z = _anchor(values)
            inner = _translate(_IDENTITY, -x, -y, -z)
            inner = _translate(_multiply(inner, values["sub"]), x, y, z)
            children = _multiply(inner, matrix)
        result = (matrix, children, alpha)
    rec._memo[key] = (line, values, parent, result)
    return result


def _geometry(rec, node, line, layer):
    world = _world(rec, node, line, layer)
    if world is None:
        return None
    m = world[0]
    bounds = _state(rec, node, line)[layer]["bounds"]
    corners = _corners(m, bounds)
    if corners is None:
        return None
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    # Direction of the layer's local x axis at its origin, also defined for zero-width layers.
    x, y = bounds[0], bounds[1]
    d = x * m[3] + y * m[7] + m[15]
    px, py = x * m[0] + y * m[4] + m[12], x * m[1] + y * m[5] + m[13]
    angle = math.degrees(math.atan2(m[1] * d - py * m[3], m[0] * d - px * m[3]))
    values = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, max(xs) - min(xs),
              max(ys) - min(ys), world[2], angle)
    if not all(map(math.isfinite, values)):
        return None
    return dict(zip(CHANNELS, values))


def _series(rec, *nodes):
    """Per node: [(point index, model geometry, presentation geometry)] while it exists.

    Nodes are walked together, sample by sample, so that they share ancestor matrices.
    """
    pending = [n for n in nodes if n.nid not in rec._series]
    if pending:
        built = {n.nid: [] for n in pending}
        previous = {n.nid: [None, None] for n in pending}
        for index, point in enumerate(rec.points):
            line = point[2]
            for node in pending:
                if line < node.added or node.removed is not None and line >= node.removed:
                    continue
                pair = [_geometry(rec, node, line, 0), _geometry(rec, node, line, 1)]
                angles = previous[node.nid]
                for layer, geometry in enumerate(pair):
                    if geometry is None:
                        continue
                    if angles[layer] is not None:
                        geometry["rotation"] += 360 * round((angles[layer] - geometry["rotation"]) / 360)
                    angles[layer] = geometry["rotation"]
                built[node.nid].append((index, pair[0], pair[1]))
        rec._series.update(built)
    return [rec._series[n.nid] for n in nodes]


# Queries

def _round(value):
    return round(value, 2) + 0.0


def _rect(geometry):
    return None if geometry is None else {key: _round(geometry[key]) for key in CHANNELS}


def _cut(text):
    return text if text is None or len(text) <= _SHOWN else text[:_SHOWN - 3] + "..."


def _size(value):
    return len(json.dumps(value).encode("ascii"))


def _label(node):
    name = " " + _cut(node.identifier)[:80] if node.identifier else ""
    return "#%d%s (%s)" % (node.nid, name, _cut(node.cls)[:120])


def _resolve(rec, selector):
    _need(type(selector) is str and 0 < len(selector) <= _TEXT, "invalid node selector")
    nodes = rec.nodes.values()
    matches = []
    if re.fullmatch(r"#\d{1,10}", selector):
        node = rec.nodes.get(int(selector[1:]))
        matches = [node] if node else []
    else:
        for test in (lambda n: n.target is not None and rec.targets[n.target] == selector,
                     lambda n: n.identifier == selector,
                     lambda n: selector in (n.cls, n.cls.split("<")[0].rsplit(".", 1)[-1])):
            matches = [n for n in nodes if test(n)]
            if matches:
                break
    if len(matches) == 1:
        return matches[0]
    pool = matches or sorted(nodes, key=lambda n: (n.target is None, not n.identifier, n.nid))
    listed = ", ".join(_label(n) for n in pool[:10]) or "none"
    raise MotionError("%s node selector %r; candidates: %s" % (
        "ambiguous" if matches else "no match for", _cut(selector), listed))


def _change_score(node):
    """Cheap local measure of how much a layer's own values moved, in points."""
    total, changed = 0.0, False
    for layer in (0, 1):
        previous = None
        for state in node.states:
            values = state[layer]
            if values is None:
                previous = None
                continue
            if previous is not None and values is not previous[0]:
                if any(values[key] != previous[0][key] for key in _SIZES):
                    changed = True
                corners = _corners(_local(values), values["bounds"])
                if corners and previous[1]:
                    total += max(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(corners, previous[1]))
                total += 100 * abs(values["opacity"] - previous[0]["opacity"])
                total += 100 * (values["hidden"] != previous[0]["hidden"])
                previous = (values, corners)
            elif previous is None:
                previous = (values, _corners(_local(values), values["bounds"]))
    first = node.states[0]
    for state in node.states[1:]:
        if (state[0] is None) != (first[0] is None) or (state[1] is None) != (first[1] is None):
            changed = True
    return total, changed


def _own_geometry_changed(node):
    first = node.states[0]
    for state in node.states[1:]:
        for old, new in zip(first, state):
            if old is not new and (old is None or new is None or any(old[k] != new[k] for k in _GEOMETRY)):
                return True
    return False


def _motion(rec, series):
    """(onset ms, end ms) of presentation motion, or (None, None)."""
    start = end = None
    reference = {}
    before = None
    for index, _, shown in series:
        if shown is None:
            continue
        t = rec.points[index][1]
        moved = False
        for key in CHANNELS:
            if key not in reference:
                reference[key] = shown[key]
            elif abs(shown[key] - reference[key]) > _MOVED[key]:
                reference[key] = shown[key]
                moved = True
        if moved:
            start, end = before if start is None else start, t
        before = t
    return start, end


def _segments(times, values, channel):
    """Monotonic runs; a reversal counts only once it exceeds the hysteresis."""
    threshold, flat = _HYSTERESIS[channel], _FLAT[channel]
    result = []
    start_t, start_v = times[0], values[0]
    direction, peak, peak_t, rest_t = 0, start_v, start_t, start_t

    def emit():
        result.append((start_t, peak_t, start_v, peak))

    for t, v in zip(times, values):
        if direction == 0:
            if abs(v - start_v) <= flat:
                start_t = t
            elif abs(v - start_v) > threshold:
                direction = 1 if v > start_v else -1
                peak, peak_t, rest_t = v, t, t
        elif direction * (v - peak) > flat:
            peak, peak_t, rest_t = v, t, t
        elif abs(v - peak) <= flat:
            rest_t = t
        elif direction * (peak - v) > threshold:
            emit()
            start_t, start_v, direction = rest_t, peak, -direction
            peak, peak_t, rest_t = v, t, t
    if direction:
        emit()
    return result


def _jumps(rec, samples, channel):
    """samples: [(point index, series position, value)] with presentation available."""
    steps = []
    for (_, at, old), (index, position, new) in zip(samples, samples[1:]):
        adjacent = position == at + 1
        steps.append((new - old if adjacent else 0.0, index))
    sizes = sorted(abs(delta) for delta, _ in steps if abs(delta) > _MOVED[channel])
    result = []
    for n, (delta, index) in enumerate(steps):
        size = abs(delta)
        if size <= 8:
            continue
        # Median of the other nonzero steps; a lone step has no motion to belong to.
        skip = bisect_right(sizes, size) - 1
        count = len(sizes) - 1
        if count:
            def other(k):
                return sizes[k if k < skip else k + 1]
            median = (other((count - 1) // 2) + other(count // 2)) / 2
            near = [abs(steps[k][0]) for k in (n - 1, n + 1) if 0 <= k < len(steps)]
            # The neighbour test keeps the steep first frame of an ease-out from counting.
            if size <= 4 * median or size <= 3 * max(near, default=0):
                continue
        _, t, _, _, late = rec.points[index]
        fact = {"type": "jump", "channel": channel, "atMs": _round(t), "delta": _round(delta)}
        if late:
            fact.update(late=True, missed=late)
        result.append(fact)
    return sorted(result, key=lambda f: -abs(f["delta"]))[:5]


def _observe(rec, node, series):
    """(segments by channel, observations, travel) from the presentation series."""
    segments, facts, travel = {}, [], 0.0
    ref = "#%d" % node.nid
    shown = [(index, position, g) for position, (index, _, g) in enumerate(series) if g is not None]
    if not shown:
        return segments, facts, travel
    times = [rec.points[index][1] for index, _, _ in shown]
    for channel in CHANNELS:
        values = [g[channel] for _, _, g in shown]
        threshold = _HYSTERESIS[channel]
        runs = _segments(times, values, channel)
        first, final = values[0], values[-1]
        net = final - first
        found = []
        if runs:
            travel += sum(abs(b - a) for _, _, a, b in runs) * (100 if channel == "opacity" else 1)
            segments[channel] = [{"fromMs": _round(f), "toMs": _round(t), "from": _round(a),
                                  "to": _round(b), "delta": _round(b - a)} for f, t, a, b in runs]
        if abs(net) > threshold:
            sign = 1 if net > 0 else -1
            if runs and (runs[0][3] - runs[0][2]) * sign < 0:
                f, t, a, b = runs[0]
                found.append({"type": "wrongWay", "channel": channel, "fromMs": _round(f),
                              "atMs": _round(t), "firstDelta": _round(b - a), "netDelta": _round(net)})
            past = [sign * (v - final) for v in values]
            amount = max(past)
            if amount > threshold:
                at = past.index(amount)
                back = next((times[k] for k in range(at, len(past)) if past[k] <= threshold), times[-1])
                found.append({"type": "overshoot", "channel": channel, "amount": _round(amount),
                              "atMs": _round(times[at]), "backMs": _round(back)})
        else:
            excursion = max((v - first for v in values), key=abs)
            if abs(excursion) > threshold:
                at = [v - first for v in values].index(excursion)
                found.append({"type": "returned", "channel": channel, "peak": _round(excursion),
                              "atMs": _round(times[at])})
        if channel in ("x", "y"):
            found += _jumps(rec, [(i, p, v) for (i, p, _), v in zip(shown, values)], channel)
        facts += [dict(fact, node=ref) for fact in found]
    index, model, presentation = series[-1]
    if index == len(rec.points) - 1 and model is not None and presentation is not None:
        delta = {k: _round(presentation[k] - model[k]) for k in CHANNELS
                 if abs(presentation[k] - model[k]) > _HYSTERESIS[k]}
        if delta:
            facts.append({"type": "unsettled", "node": ref, "atMs": _round(times[-1]), "delta": delta})
    return segments, facts, travel


def _entry(rec, node):
    series, = _series(rec, node)
    segments, facts, travel = _observe(rec, node, series)
    start, end = _motion(rec, series)
    shown = [g for _, _, g in series if g is not None]
    model = next((g for _, g, _ in reversed(series) if g is not None), None)
    cut = any(len(runs) > 24 for runs in segments.values()) or len(node.animations) > 16
    entry = {
        "ref": "#%d" % node.nid, "class": _cut(node.cls), "id": _cut(node.identifier),
        "target": None if node.target is None else rec.targets[node.target],
        "appearedMs": _round(rec.lines[node.added][1]) if node.added else None,
        "removedMs": None if node.removed is None else _round(rec.lines[node.removed][1]),
        "startMs": None if start is None else _round(start),
        "endMs": None if end is None else _round(end),
        "from": _rect(shown[0]) if shown else None, "to": _rect(shown[-1]) if shown else None,
        "model": _rect(model),
        "animations": [dict(anim, firstSeenMs=_round(t)) for anim, t in node.animations[:16]],
        "segments": {key: runs[:24] for key, runs in segments.items()},
    }
    if start is not None and not _own_geometry_changed(node):
        entry["inherited"] = True
    if cut:
        entry["truncated"] = True
    return entry, facts, travel


def report(rec, *, limit=20):
    _need(type(limit) is int, "invalid limit")
    limit = max(1, min(limit, 100))
    targets = sorted((n for n in rec.nodes.values() if n.target is not None),
                     key=lambda n: (n.target, n.nid))
    changed = []
    for node in rec.nodes.values():
        if node.target is None and len(node.states) > 1:
            score, moved = _change_score(node)
            if moved:
                changed.append((-score, node.nid, node))
    changed.sort()
    shown_targets = targets[:limit]
    others = [node for _, _, node in changed[:limit - len(shown_targets)]]
    _series(rec, *shown_targets, *others)
    entries = [_entry(rec, node) for node in shown_targets]
    entries += sorted((_entry(rec, node) for node in others), key=lambda e: -e[2])
    truncated = len(targets) + len(changed) > len(entries)
    observations = [fact for _, facts, _ in entries for fact in facts]

    late_lines, previous = [], 0.0
    for _, t, late, hold, _ in rec.lines:
        if late:
            late_lines.append((late, t - (previous if hold is None else hold), t))
        previous = t
    notes = []
    if rec.footer is None:
        notes.append("interrupted: no end line; later samples are unknown")
    elif rec.reason in ("limit", "background"):
        notes.append("recording ended early: " + rec.reason)
    if len(rec.lines) == 1:
        notes.append("nothing changed while recording; the animation may have run before start or after the end")
    cut_samples = sum(1 for line in rec.lines if line[4])
    if cut_samples:
        notes.append("%d samples were truncated by the node or depth limit" % cut_samples)
    unseen = sum(1 for e in entries if e[0]["from"] is None)
    if unseen:
        notes.append("%d listed nodes have no presentation geometry" % unseen)
    if truncated:
        notes.append("node list cut: %d nodes not listed" % (len(targets) + len(changed) - len(entries)))
    footer = rec.footer or {}
    found = []
    for position, target in enumerate(rec.targets):
        ids = [n.nid for n in targets if n.target == position]
        found.append({"target": target, "found": bool(ids), "ids": ids[:20]})
    result = {
        "recordingId": rec.recording_id, "targets": found, "durationMs": _round(rec.end_ms),
        "reason": rec.reason, "samples": rec.samples,
        "changedFrames": footer.get("changedFrames", len(rec.lines)),
        "late": {"count": sum(item[0] for item in late_lines),
                 "atMs": [_round(item[2]) for item in late_lines[:50]],
                 "worst": [{"atMs": _round(t), "missed": n, "intervalMs": _round(gap)}
                           for n, gap, t in sorted(late_lines, key=lambda x: (-x[1], x[2]))[:5]]},
        "cost": {key: footer.get(key) for key in ("maxSampleMs", "meanSampleMs")},
        "coverage": notes, "nodes": [entry for entry, _, _ in entries],
        "observations": observations[:100], "truncated": truncated or len(observations) > 100,
    }
    while _size(result) > _OUTPUT_BYTES and (result["nodes"] or result["observations"]):
        result["truncated"] = True
        if result["nodes"]:
            result["nodes"].pop()
        else:
            result["observations"].pop()
    return result


def frames(rec, node, *, after=-1, limit=60):
    _need(type(after) is int and type(limit) is int, "invalid after or limit")
    limit = max(1, min(limit, 240))
    found = _resolve(rec, node)
    series = [row for row in _series(rec, found)[0] if rec.points[row[0]][0] > after]
    rows = []
    for index, model, presentation in series[:limit]:
        i, t, _, held, late = rec.points[index]
        row = {"i": i, "tMs": _round(t), "model": _rect(model), "presentation": _rect(presentation)}
        if held:
            row["held"] = True
        if late:
            row["late"] = late
        rows.append(row)
    return {"recordingId": rec.recording_id, "ref": "#%d" % found.nid, "class": _cut(found.cls),
            "id": _cut(found.identifier), "frames": rows,
            "nextAfter": rows[-1]["i"] if rows else None, "truncated": len(series) > limit}


def tree(rec, at_ms, *, limit=400):
    _need(type(at_ms) in (int, float) and -1e12 <= at_ms <= 1e12, "invalid time")
    _need(type(limit) is int, "invalid limit")
    limit = max(1, min(limit, MAX_NODES))
    _need(rec.points, "recording has no samples")
    i, t, line, _, _ = rec.points[max(0, bisect_right(rec.times, at_ms) - 1)]

    def alive(node):
        return node.added <= line and (node.removed is None or node.removed > line)

    stack = [n for n in rec.nodes.values() if n.parent is None and alive(n)][::-1]
    rows, size, truncated = [], 0, False
    while stack:
        node = stack.pop()
        row = {"ref": "#%d" % node.nid, "parent": None if node.parent is None else "#%d" % node.parent,
               "class": _cut(node.cls), "id": _cut(node.identifier),
               "model": _rect(_geometry(rec, node, line, 0)),
               "presentation": _rect(_geometry(rec, node, line, 1))}
        if node.target is not None:
            row["target"] = rec.targets[node.target]
        if node.ctx:
            row["ctx"] = True
        size += _size(row) + 2
        if len(rows) >= limit or size > _OUTPUT_BYTES:
            truncated = True
            break
        rows.append(row)
        stack.extend(rec.nodes[c] for c in reversed(node.children) if alive(rec.nodes[c]))
    return {"recordingId": rec.recording_id, "i": i, "tMs": _round(t), "nodes": rows,
            "truncated": truncated}


def _sampler(rec, series, onset):
    """Presentation by time since onset: exact samples, else between adjacent ones only."""
    times = [round(rec.points[index][1] - onset, 2) for index, _, _ in series]

    def at(u):
        right = bisect_right(times, u)
        if not right:
            return None
        low = series[right - 1][2]
        if times[right - 1] == u:
            return low
        if right == len(times):
            return None
        high = series[right][2]
        if low is None or high is None:
            return None
        part = (u - times[right - 1]) / (times[right] - times[right - 1])
        turn = (high["rotation"] - low["rotation"] + 180) % 360 - 180
        result = {k: low[k] + (high[k] - low[k]) * part for k in CHANNELS}
        result["rotation"] = low["rotation"] + turn * part
        return result

    return times, at


def _difference(channel, a, b):
    delta = a[channel] - b[channel]
    return (delta + 180) % 360 - 180 if channel == "rotation" else delta


def compare(rec_a, node_a, rec_b, node_b, *, tolerance=0.5):
    _need(type(tolerance) in (int, float) and 0 <= tolerance <= 100, "tolerance must be 0..100")
    a, b = _resolve(rec_a, node_a), _resolve(rec_b, node_b)
    (series_a,), (series_b,) = _series(rec_a, a), _series(rec_b, b)
    same = rec_a is rec_b or rec_a.recording_id == rec_b.recording_id
    limits = dict.fromkeys(("x", "y", "w", "h"), float(tolerance))
    limits.update(opacity=0.02, rotation=min(float(tolerance), 1.0))
    pairs, onsets = [], None
    if same:
        first = {rec_a.points[i][0]: (rec_a.points[i][1], g) for i, _, g in series_a}
        second = {rec_b.points[i][0]: (rec_b.points[i][1], g) for i, _, g in series_b}
        for i in sorted(set(first) | set(second)):
            t = (first.get(i) or second[i])[0]
            pairs.append((t, first.get(i, (0, None))[1], second.get(i, (0, None))[1]))
        base = 0.0
    else:
        onsets = [_motion(rec, series)[0] for rec, series in ((rec_a, series_a), (rec_b, series_b))]
        starts = [onset if onset is not None else (rec.points[series[0][0]][1] if series else 0.0)
                  for onset, rec, series in zip(onsets, (rec_a, rec_b), (series_a, series_b))]
        times_a, at_a = _sampler(rec_a, series_a, starts[0])
        times_b, at_b = _sampler(rec_b, series_b, starts[1])
        base = starts[0]
        pairs = [(u, at_a(u), at_b(u)) for u in sorted(set(times_a) | set(times_b))]

    rows, missing, open_side = [], [], None
    for u, left, right in pairs:
        t = u + base
        side = "a" if left is not None and right is None else "b" if right is not None and left is None else None
        if side:
            if side == open_side:
                missing[-1]["toMs"] = _round(t)
            else:
                missing.append({"only": side, "fromMs": _round(t), "toMs": _round(t)})
        open_side = side
        if left is not None and right is not None:
            rows.append((t, left, right, {k: _difference(k, left, right) for k in CHANNELS}))

    result = {
        "a": {"recordingId": rec_a.recording_id, "ref": "#%d" % a.nid, "class": _cut(a.cls), "id": _cut(a.identifier)},
        "b": {"recordingId": rec_b.recording_id, "ref": "#%d" % b.nid, "class": _cut(b.cls), "id": _cut(b.identifier)},
        "alignment": "samples" if same else "motionOnset", "tolerance": limits,
        "samplesCompared": len(rows), "aligned": None, "constantOffset": None, "firstDivergenceMs": None,
        "channels": {}, "worst": [], "missing": missing[:20], "truncated": len(missing) > 20,
    }
    if onsets is not None:
        result["onsetMs"] = {key: None if t is None else _round(t) for key, t in zip("ab", onsets)}
    if not rows:
        return result

    def over(delta):
        return any(abs(delta[k]) > limits[k] + 1e-6 for k in CHANNELS)

    for k in CHANNELS:
        t, delta = max(((row[0], row[3][k]) for row in rows), key=lambda x: abs(x[1]))
        result["channels"][k] = {"maxDelta": _round(abs(delta)), "atMs": _round(t)}
    offset = rows[0][3]
    drift = {k: max(abs(row[3][k] - offset[k]) for row in rows) for k in CHANNELS}
    result["constantOffset"] = {"offset": {k: _round(offset[k]) for k in CHANNELS},
                                "maxDelta": {k: _round(drift[k]) for k in CHANNELS},
                                "aligned": not over(drift)}
    diverged = next((row[0] for row in rows if over(row[3])), None)
    result["aligned"] = diverged is None
    result["firstDivergenceMs"] = None if diverged is None else _round(diverged)
    worst = sorted(rows, key=lambda row: -max(abs(row[3][k]) / max(limits[k], 1e-6) for k in CHANNELS))
    result["worst"] = [{"atMs": _round(t), "a": _rect(left), "b": _rect(right),
                        "delta": {k: _round(delta[k]) for k in CHANNELS}}
                       for t, left, right, delta in worst[:5]]
    return result
