"""Make the original evidence, verdicts and thresholds inspectable without a web service."""

import itertools
import math
import re
import secrets
from html import escape
from pathlib import Path

from .common import atomic, home, mkdir, now, write_json
from .errors import Failure, require
from .pixelcheck import compare
from .pngcodec import read_png, write_png
from .trio_project import TARGETS, digest

NAMES = {"ios": "iOS", "android": "Android", "harmony": "HarmonyOS"}


def output(path=None):
    if path:
        folder = Path(path).expanduser().absolute()
        mkdir(folder.parent)
    else:
        folder = mkdir(mkdir(home()) / "runs") / ("trio-" + secrets.token_hex(8))
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        raise Failure("OUTPUT_EXISTS", "Choose a new directory for this report.") from None
    return folder.resolve()


def settings(args, default=None):
    if args.strict:
        require(
            not any(getattr(args, key) is not None for key in ("size", "tolerance", "max_fraction", "max_mean")),
            "use --strict alone",
        )
        return {"strict": True}
    size = default or [390, 740]
    if args.size:
        match = re.fullmatch(r"([1-9]\d{0,3})x([1-9]\d{0,3})", args.size)
        require(match and max(map(int, match.groups())) <= 4096, "size such as 390x740, max 4096 per side")
        size = [int(i) for i in match.groups()]
    limits = {"tolerance": 20, "max_fraction": 0.04, "max_mean": 5.0}
    for key, limit in zip(limits, (255, 1, 255)):
        value = getattr(args, key)
        if value is not None:
            require(math.isfinite(value) and 0 <= value <= limit, key)
            limits[key] = value
    return {"size": size, **limits}


def compare_pairs(report, folder, opts):
    results = report["platforms"]
    pairs = []
    for a, b in itertools.combinations(results, 2):
        first = results[a].get("captures", {})
        second = results[b].get("captures", {})
        for stage in first:
            if stage not in second:
                continue
            left, right = first[stage], second[stage]
            heatmap = folder / f"{stage}.{a}-{b}.diff.png"
            limits = opts
            if opts.get("strict"):
                width, height, _ = read_png(left["path"])
                limits = {"size": (width, height), "tolerance": 0, "max_fraction": 0, "max_mean": 0}
            record = compare(left["path"], right["path"], heatmap, **limits)
            if opts.get("strict") and record["referenceSize"] != record["actualSize"]:
                record.update(passed=False, reason="SIZE_MISMATCH")
            pairs.append({"stage": stage, "from": a, "to": b, "heatmap": str(heatmap), **record})
    report["comparisons"] = pairs
    report["comparisonSettings"] = opts
    expected = len(report["checkpoints"]) * len(results) * (len(results) - 1) // 2
    if any(not row["passed"] for row in pairs):
        report["consistent"] = False
        report["phase"] = "failed"
    elif expected and len(pairs) == expected:
        report["consistent"] = True
    else:
        report["consistent"] = None
        if expected and report["phase"] == "verified":
            report["phase"] = "blocked"
            report["error"] = {"code": "INCOMPLETE_EVIDENCE", "message": "Missing screenshot pairs."}


def compare_files(args):
    sources = {name: Path(getattr(args, name)).expanduser() for name in TARGETS if getattr(args, name)}
    require(len(sources) >= 2, "at least two screenshots")
    opts = settings(args)
    folder = output(args.out)
    report = {
        "action": "compare",
        "started": now(),
        "phase": "verified",
        "checkpoints": ["screen"],
        "platforms": {},
    }
    try:
        for p, file in sources.items():
            dest = folder / f"screen.{p}.png"
            write_png(dest, *read_png(file))
            capture = {"path": str(dest), "sha256": digest(dest.read_bytes())}
            report["platforms"][p] = {"phase": "loaded", "captures": {"screen": capture}}
        compare_pairs(report, folder, opts)
    except ValueError as exc:
        raise Failure("INVALID_PNG", str(exc)) from exc
    return finish(report, folder)


def finish(report, folder):
    report.update(finished=now(), report=str(folder / "report.json"))
    if report["action"] in ("verify", "compare"):
        report["preview"] = str(folder / "index.html")
        report["passed"] = report["phase"] == "verified"
        atomic(folder / "index.html", page(report).encode(), exclusive=True)
    write_json(folder / "report.json", report)
    return report


def page(report):
    states = report["platforms"]
    good = report["phase"] == "verified"
    title = escape(report.get("name", "Screenshot comparison"))
    cards = []
    for key, state in states.items():
        info = state.get("error", {}).get("message")
        if not info and "assertions" in state:
            info = f"{state['assertions']} labels checked · {len(state.get('steps', []))} steps"
        ok = state["phase"] in ("verified", "loaded")
        cards.append(
            f'<article><h3>{NAMES[key]} <span class="{"good" if ok else "bad"}">{escape(state["phase"])}</span></h3><p>{escape(info or "PNG input")}</p></article>'
        )
    nav = []
    sections = []
    for index, name in enumerate(report["checkpoints"], 1):
        nav.append(f'<a href="#point-{index}">{escape(name)}</a>')
        screens = []
        for p, state in states.items():
            cap = state.get("captures", {}).get(name)
            if not cap:
                screens.append(f"<div><h3>{NAMES[p]}</h3><p>No capture</p></div>")
                continue
            src = escape(Path(cap["path"]).name)
            full = escape(Path(cap.get("screen", cap["path"])).name)
            screens.append(
                f'<div><h3>{NAMES[p]}</h3><a href="{full}"><img src="{src}" alt="{NAMES[p]} · {escape(name)}"></a></div>'
            )
        diffs = []
        for pair in report.get("comparisons", []):
            if pair["stage"] != name:
                continue
            pairname = NAMES[pair["from"]] + " / " + NAMES[pair["to"]]
            heat = escape(Path(pair["heatmap"]).name)
            limits = pair["thresholds"]
            verdict = "Pass" if pair["passed"] else "Different"
            diffs.append(f"""<details><summary><b>{pairname}</b>
<span>{pair["changedFraction"]:.2%} changed · mean {pair["meanError"]:.2f}</span>
<span class="{"good" if pair["passed"] else "bad"}">{verdict}</span></summary>
<p>Compared at {pair["size"][0]} × {pair["size"][1]}. A change exceeds {limits["tolerance"]} in any channel.
Limits are {limits["maxFraction"]:.2%} changed and {limits["maxMean"]:.2f} mean absolute channel error.
{escape(pair.get("reason", ""))}</p>
<a href="{heat}"><img src="{heat}" alt="Difference heatmap for {pairname}"></a></details>""")
        sections.append(f"""<section id="point-{index}"><h2><small>{index:02}</small> {escape(name)}</h2>
<div class="grid screens">{"".join(screens)}</div>{"".join(diffs)}</section>""")
    n = len(report.get("comparisons", []))
    error = report.get("error", {}).get("message", "")
    css = Path(__file__).with_name("trio_report.css").read_text()
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src 'self' file:">
<title>{title} · SimHarbor</title><style>{css}</style></head>
<body><main><header>
<div class="bar"><strong><i></i>SimHarbor</strong><a href="report.json">JSON report ↗</a></div>
<div class="bar"><h1>{title}</h1><span class="{"good" if good else "bad"}">{escape(report["phase"])}</span></div>
<p>{len(states)} platforms · {len(report["checkpoints"])} checkpoints · {n} visual comparisons · {escape(report["started"][:16].replace("T", " "))} UTC</p>
<p>{escape(error)}</p></header><div class="grid">{"".join(cards)}</div>
<p>Open a screenshot for the full screen. Expand a pair to inspect its heatmap and limits.</p>
<nav>{"".join(nav)}</nav>{"".join(sections)}</main></body></html>"""
