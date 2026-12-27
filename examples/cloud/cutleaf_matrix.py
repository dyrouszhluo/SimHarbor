"""Run or recover five Cutleaf crops using only the public sandbox CLI."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SANDBOX = ROOT / "scripts/sandbox"
# The independent sample contract is in display order, from wide to tall.
SIZES = {"16:9": (1280, 720), "4:3": (960, 720), "1:1": (720, 720), "4:5": (576, 720), "9:16": (720, 1280)}
PLATFORMS = ("ios", "android", "harmony")


class BatchFailed(Exception):
    """Keep the sandbox's structured job IDs and failed stages for the calling agent."""


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="mode", required=True)
    run = actions.add_parser("run", help="run trusted native projects on this Mac")
    collect = actions.add_parser("collect", help="only recover five finished batches, never start devices")
    for command in (run, collect):
        command.add_argument("--out", required=True, type=Path, help="new output directory outside Cutleaf")
        command.add_argument(
            "--batch", metavar="RATIO=ID", action="append", default=[], help="reuse a finished batch"
        )
        command.add_argument(
            "--from-matrix",
            type=Path,
            metavar="FILE",
            help="reread completed batch IDs from matrix.json (run also requires --workspace and --at)",
        )
    run.add_argument("--workspace")
    run.add_argument("--at")
    run.add_argument("--profile", choices=("xcode", "bazel"), help="default Xcode, or the saved matrix profile")
    run.add_argument("--device-limit", type=int, choices=(1, 2, 3), default=2)
    for flag in ("offline", "allow-harmony-window", "allow-unsigned-emulator", "keep-failure-log"):
        run.add_argument("--" + flag, action="store_true")
    args = parser.parse_args(argv)
    if args.from_matrix:
        # The file is a list of references, never a local verdict or permission to
        # execute an arbitrary workspace. The operator pins any new native code.
        try:
            previous = json.loads(args.from_matrix.read_bytes())
            saved = previous["crops"]
            if not isinstance(saved, dict) or not saved or not saved.keys() <= SIZES.keys():
                parser.error("expected at least one completed crop in matrix.json")
            if args.mode == "run":
                if not args.workspace or (args.workspace, args.at) != (
                    previous["workspace"],
                    previous["revision"],
                ):
                    parser.error("pin the reviewed --workspace and --at from matrix.json")
                if previous["profile"] not in ("xcode", "bazel") or args.profile not in (
                    None,
                    previous["profile"],
                ):
                    parser.error("use the same build profile as matrix.json")
                args.profile = previous["profile"]
            args.batch.extend(crop + "=" + row["batchId"] for crop, row in saved.items())
        except (OSError, ValueError, TypeError, KeyError) as exc:
            parser.error(f"invalid matrix.json: {exc}")
    args.batches = {}
    for item in args.batch:
        crop, _, batch = item.partition("=")
        if crop not in SIZES or not re.fullmatch("[0-9a-f]{32}", batch):
            parser.error("expected --batch RATIO=ID, e.g. 4:5=<32 lowercase hex digits>")
        if crop in args.batches or batch in args.batches.values():
            parser.error("each crop and batch may appear only once")
        args.batches[crop] = batch
    if args.mode == "collect":
        if args.batches.keys() != SIZES.keys():
            parser.error("collect requires one --batch for each of " + ", ".join(SIZES))
    else:
        args.profile = args.profile or "xcode"
        if bool(args.workspace) != bool(args.at) or (args.batches and not args.workspace):
            parser.error("supply both --workspace and --at when pinning a source or reusing batches")
        if args.batches.keys() == SIZES.keys():
            parser.error("use collect for a complete set of finished batches")
    return args


def invoke(command, out):
    # Let progress through to stderr, keeping stdout machine-readable.
    result = subprocess.run([str(SANDBOX), *command, "--out", str(out)], stdout=subprocess.PIPE, check=False)
    reply = json.loads(result.stdout)
    if not isinstance(reply, dict):
        raise ValueError("invalid sandbox reply")
    if result.returncode or not reply.get("ok"):
        error = reply.get("error")
        if isinstance(error, dict):
            raise BatchFailed(error)
        if isinstance(reply.get("data"), dict):
            data = reply["data"]
            raise BatchFailed(
                {
                    "code": "COMPARISON_FAILED",
                    "message": f"inspect {out / 'comparison.json'}",
                    **{k: data[k] for k in ("batchId", "revision", "workspace", "agreement") if k in data},
                }
            )
        raise ValueError(f"comparison failed, inspect {out / 'comparison.json'}")
    return reply["data"]


def summarize(data, crop):
    if data["crop"] != crop or data.get("look", "Mono") != "Mono" or data["agreement"]["passed"] is not True:
        raise ValueError(f"wrong crop, look or failed comparison for {crop}")
    apps, pairs = data["platforms"], data["pairs"]
    if set(apps) != set(PLATFORMS) or len(pairs) != 3:
        raise ValueError("expected all three phones and comparisons")
    for os_name, app in apps.items():
        media = app["media"]
        if (media["width"], media["height"]) != SIZES[crop] or app["passed"] is not True:
            raise ValueError(f"{os_name} did not export the expected {crop} movie")
        if app["debug"]["top"]["name"] != "split" or app["frames"]["count"] != 113:
            raise ValueError(f"{os_name} missing the business breakpoint or 113 decoded frames")
    return {
        "batchId": data["batchId"],
        "current": data["current"],
        "builders": {k: apps[k]["builder"] for k in PLATFORMS},
        "tests": {k: apps[k]["tests"] for k in PLATFORMS if "tests" in apps[k]},
        "jobs": {k: apps[k]["jobId"] for k in PLATFORMS},
        "dimensions": list(SIZES[crop]),
        "maxPtsDeltaMs": max(p["frames"]["maxPtsDeltaMs"] for p in pairs),
        "minLumaCorrelation": min(p["frames"]["minLumaCorrelation"] for p in pairs),
        "peakLumaMae": max(p["frames"]["peakLumaMae"] for p in pairs),
        "maxAbsAudioLagMs": max(abs(p["sound"]["audioLagMs"]) for p in apps.values()),
        "report": crop.replace(":", "x") + "/index.html",
    }


def render(out, report):
    # Only fixed slugs enter href/src. No endpoint, user paths or credentials in the page.
    cards = []
    for crop, (width, height) in SIZES.items():
        row = report["crops"][crop]
        slug = crop.replace(":", "x")
        cards.append(
            f'<a href="{slug}/index.html"><strong>{crop}<span>↗</span></strong>'
            f'<div><video preload="metadata" muted playsinline aria-hidden="true" '
            f'src="{slug}/ios/Cutleaf.mp4#t=2.0"></video></div>'
            f"<b>{width} × {height}</b><dl>"
            f"<dt>最低亮度相关</dt><dd>{row['minLumaCorrelation']:.4f}</dd>"
            f"<dt>单帧最大误差</dt><dd>{row['peakLumaMae']:.2f}</dd>"
            f"<dt>帧时间差</dt><dd>{row['maxPtsDeltaMs']:.2f} ms</dd>"
            f"<dt>音频偏移</dt><dd>{row['maxAbsAudioLagMs']:.1f} ms</dd>"
            "</dl><em>查看三端对比 →</em></a>"
        )
    status = "当前版本" if all(c["current"] for c in report["crops"].values()) else "历史版本"
    profile = "Xcode · XCTest" if report["profile"] == "xcode" else "Bazel · 未运行 XCTest"
    page = (HERE / "matrix.html").read_text("utf-8")
    page = page.replace("{{cards}}", "".join(cards)).replace("{{status}}", f"{profile} · {status}")
    page = page.replace("{{revision}}", escape(report["revision"]))
    shutil.copyfile(HERE / "matrix.css", out / "matrix.css")
    (out / "index.html").write_text(page, encoding="utf-8")


def run(args):
    out = args.out.expanduser().absolute()
    if out.resolve().is_relative_to((ROOT / "examples/Cutleaf").resolve()):
        raise ValueError("use an output directory outside examples/Cutleaf")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    pin = None
    if args.mode == "run" and args.workspace:
        pin = args.workspace, args.at
    report = {"crops": {}}
    # Validate all reused evidence before allowing a fresh native build.
    pending = [crop for crop in ("9:16", "16:9", "4:5", "4:3", "1:1") if crop not in args.batches]
    for crop in [*args.batches, *pending]:
        if crop in args.batches:
            command = ["collect", "--batch-id", args.batches[crop]]
        else:
            command = [
                "cutleaf",
                "--crop",
                crop,
                "--profile",
                args.profile,
                "--device-limit",
                str(args.device_limit),
            ]
            if pin:
                command.extend(["--workspace", pin[0], "--at", pin[1]])
            for flag in ("offline", "allow_harmony_window", "allow_unsigned_emulator", "keep_failure_log"):
                if getattr(args, flag):
                    command.append("--" + flag.replace("_", "-"))
        print(f"{crop}  {command[0]}", file=sys.stderr, flush=True)
        data = invoke(command, out / crop.replace(":", "x"))
        identity = data["workspace"], data["revision"]
        if pin and identity != pin:
            raise ValueError("all five crops must use the same workspace and revision")
        pin = identity
        if crop in args.batches and data["batchId"] != args.batches[crop]:
            raise ValueError("unexpected batch identity")
        if report.setdefault("sourceSha256", data["sourceSha256"]) != data["sourceSha256"]:
            raise ValueError("mixed video sources")
        row = summarize(data, crop)
        builder = row["builders"]["ios"]
        if builder not in ("xcode", "bazel") or report.setdefault("profile", builder) != builder:
            raise ValueError("all five crops must use the same iOS builder")
        if args.mode == "run" and args.profile != builder:
            raise ValueError(f"this batch requires --profile {builder}")
        if ("ios" in row["tests"]) != (builder == "xcode") or "android" not in row["tests"]:
            raise ValueError("missing or unexpected native test results for this build profile")
        report.update(workspace=pin[0], revision=pin[1])
        report["crops"][crop] = row
        print(
            f"{crop}  --batch {crop}={data['batchId']}  --workspace {pin[0]} --at {pin[1]}",
            file=sys.stderr,
            flush=True,
        )
        # Interruption while saving the next result must leave the last receipt readable.
        temp = out / ".matrix.tmp"
        temp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        temp.replace(out / "matrix.json")
    render(out, report)
    return {**report, "preview": str(out / "index.html")}


def main(argv=None):
    args = arguments(argv)
    mask = os.umask(0o077)
    try:
        print(json.dumps({"ok": True, "data": run(args)}))
        return 0
    except BatchFailed as exc:
        print(json.dumps({"ok": False, "error": exc.args[0]}, ensure_ascii=False))
        return 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(
            json.dumps({"ok": False, "error": {"code": "MATRIX_ERROR", "message": str(exc)}}, ensure_ascii=False)
        )
        return 1
    finally:
        os.umask(mask)


if __name__ == "__main__":
    raise SystemExit(main())
