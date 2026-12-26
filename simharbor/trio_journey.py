"""Run an app's bounded, declarative journey through the actual mobile UI."""

import re
import shutil
import time
from pathlib import Path

from . import android
from .common import parse_json
from .errors import Failure, require
from .pngcodec import read_png, write_png
from .trio_project import digest, read


def parse_flow(data):
    require(len(data) <= 64 * 1024, "flow size")
    flow = parse_json(data)
    require(isinstance(flow, dict) and set(flow) <= {"steps", "version", "viewport"}, "flow")
    require(type(flow.get("version")) is int and flow["version"] == 1, "flow version")
    steps = flow.get("steps")
    require(isinstance(steps, list) and 1 <= len(steps) <= 64, "1 to 64 steps")
    if "viewport" in flow:
        dims = flow["viewport"]
        require(
            isinstance(dims, list) and len(dims) == 2 and all(type(d) is int and 100 <= d <= 2048 for d in dims),
            "logical viewport",
        )
    captures = set()
    for step in steps:
        require(type(step) is dict, "step")
        if set(step) == {"tap"}:
            labels = [step["tap"]]
        elif set(step) == {"relaunch"}:
            require(step["relaunch"] is True, "relaunch")
            continue
        else:
            require("expect" in step and set(step) <= {"expect", "capture"}, "step operation")
            labels = step["expect"]
            require(isinstance(labels, list) and 1 <= len(labels) <= 16, "expected labels")
            if "capture" in step:
                name = step["capture"]
                require(
                    isinstance(name, str)
                    and re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name)
                    and name not in captures,
                    "unique capture name",
                )
                captures.add(name)
        require(
            all(
                type(label) is str and label.strip() and label.isprintable() and len(label) <= 256
                for label in labels
            ),
            "label",
        )
        require(len(set(labels)) == len(labels), "distinct expected labels")
    require("capture" in steps[-1] and len(captures) <= 12, "end with a captured assertion, at most 12 captures")
    return {**flow, "sha256": digest(data)}


def load_flow(project, path=None):
    if path is None:
        return parse_flow(read(project.root, "acceptance.json", 65536))
    path = Path(path).expanduser()
    require(path.is_file() and not path.is_symlink(), "flow file")
    with path.open("rb") as f:
        return parse_flow(f.read(65537))


def content_frame(platform, tree, width, height, viewport):
    """Only remove OS chrome and the shared page's declared letterbox. Never infer from pixels."""
    nodes = tree["nodes"]
    if platform == "ios":
        node = next((n for n in nodes if n.get("id") == "trio.web" and n["role"] == "WebView"), None)
        if node is None:
            raise Failure("VIEWPORT_MISSING", "Cannot locate the iOS WebView.", 3)
        _, _, sw, sh = tree["screen"]
        require(sw > 0 and sh > 0, "iOS screen")
        x, y, w, h = node["frame"]
        left, top, right, bottom = (
            round(x * width / sw),
            round(y * height / sh),
            round((x + w) * width / sw),
            round((y + h) * height / sh),
        )
    else:
        node = next(
            (
                n
                for n in nodes
                if (platform == "android" and n.get("type") == "android.webkit.WebView")
                or (platform == "harmony" and n.get("id") == "web")
            ),
            None,
        )
        if node is None:
            raise Failure("VIEWPORT_MISSING", f"Cannot locate the {platform} WebView.", 3)
        left, top, right, bottom = node["bounds"]
    require(0 <= left < right <= width and 0 <= top < bottom <= height, "web view inside screenshot")
    w, h = right - left, bottom - top
    if viewport:
        scale = min(w / viewport[0], h / viewport[1])
        cw, ch = [round(v * scale) for v in viewport]
        left += round((w - cw) / 2)
        top += round((h - ch) / 2)
        w, h = cw, ch
    return left, top, w, h


def capture(platform, target, tree, viewport, folder, name):
    original = folder / f"{name}.{platform}.screen.png"
    if platform == "ios":
        shutil.copyfile(target.call("screenshot")["path"], original)
    elif platform == "android":
        require(android.foreground(target) == target.state["package"], "bound app")
        android.artifact(target, original)
    else:
        target.screenshot(original)
    width, height, pixels = read_png(original)
    x, y, w, h = content_frame(platform, tree, width, height, viewport)
    region = b"".join(pixels[(row * width + x) * 3 : (row * width + x + w) * 3] for row in range(y, y + h))
    path = folder / f"{name}.{platform}.png"
    write_png(path, w, h, region)
    return {"path": str(path), "screen": str(original), "crop": [x, y, w, h], "sha256": digest(path.read_bytes())}


def snapshot(platform, target):
    if platform == "ios":
        return target.call("ui.tree")
    if platform == "android":
        result = android.tree(target)
        if result["package"] != target.state["package"]:
            raise Failure("APP_NOT_FOREGROUND", "The app must own the screen.", 3)
        return result
    return target.tree()


def expect(platform, target, labels, timeout=35):
    """A cold WebView can initially have no children. Only observations are retried."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            tree = snapshot(platform, target)
        except Failure as exc:
            if exc.code not in ("UI_UNAVAILABLE", "APP_NOT_FOREGROUND") or time.monotonic() >= deadline:
                raise
        else:
            visible = {n["label"] for n in tree["nodes"]}
            missing = [label for label in labels if label not in visible]
            if not missing:
                return tree
            if time.monotonic() >= deadline:
                raise Failure(
                    "ASSERTION_FAILED", "Expected labels were missing on the same screen.", 1, missing=missing
                )
        time.sleep(0.3)


def tap(platform, target, label):
    selector = {"label": label}
    if platform == "ios":
        target.call("ui.tap", selector)
    elif platform == "android":
        require(android.foreground(target) == target.state["package"], "bound app")
        android.interact(target, "ui.tap", selector)
    else:
        target.interact("ui.tap", selector)


def relaunch(platform, target):
    if platform == "ios":
        target.call("app.terminate")
        target.call("app.launch")
    elif platform == "android":
        android.launch(target)  # Android am start -S force-stops the package first.
    else:
        target.stop()
        target.launch()


def run(platform, target, flow, folder, result):
    result.update(steps=[], assertions=0, captures={})
    for number, step in enumerate(flow["steps"], 1):
        result["step"] = number
        if "expect" in step:
            tree = expect(platform, target, step["expect"])
            result["assertions"] += len(step["expect"])
            if "capture" in step:
                name = step["capture"]
                result["captures"][name] = capture(platform, target, tree, flow.get("viewport"), folder, name)
        elif "tap" in step:
            tap(platform, target, step["tap"])
        else:
            relaunch(platform, target)
        result["steps"].append(step)
    result.pop("step")
    result["phase"] = "verified"
