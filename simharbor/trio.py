"""Three mobile hosts, one shared project and one reproducible acceptance flow."""

import time
from pathlib import Path

from . import android, devices, harmony, trio_journey, trio_report, trio_runner
from .common import home, locked, mkdir, now, write_json
from .errors import Failure, require
from .trio_project import TARGETS, Project, digest, generate


def register(commands):
    parser = commands.add_parser("trio", help="Create and test one offline app on iOS, Android and HarmonyOS")
    actions = parser.add_subparsers(dest="trio_action", required=True)

    def project(action, help_text):
        p = actions.add_parser(action, help=help_text)
        p.add_argument("directory", type=Path)
        return p

    def platforms(p):
        p.add_argument(
            "--platforms",
            default=",".join(TARGETS),
            help="Comma-separated selection, defaults to ios,android,harmony",
        )

    def thresholds(p):
        p.add_argument(
            "--strict", action="store_true", help="Require identical image dimensions and decoded RGB pixels"
        )
        p.add_argument("--size", help="Comparison size WIDTHxHEIGHT (default declared viewport or 390x740)")
        p.add_argument(
            "--tolerance", type=int, help="Maximum change per channel before counting a pixel (default 20)"
        )
        p.add_argument("--max-fraction", type=float, help="Changed fraction allowed, 0 to 1 (default 0.04)")
        p.add_argument("--max-mean", type=float, help="Allowed mean absolute channel error (default 5)")

    p = project("new", "Generate a new shared app and three native shells")
    p.add_argument("--template", choices=("blank", "ledger"), default="ledger")
    p.add_argument("--name")
    p.add_argument("--bundle")
    project("sync", "Repack shared/ into all native projects")
    project("check", "Check freshness without changing the project")
    platforms(actions.add_parser("doctor", help="Check the selected builders and device tools"))
    for action, description in (
        ("build", "Build selected debug packages and check their embedded content"),
        ("run", "Build, install and launch on project-bound devices"),
        ("verify", "Run acceptance.json and compare the observed screens"),
        ("stop", "Stop this project's iOS and Android devices, optionally a selected Harmony app"),
    ):
        p = project(action, description)
        platforms(p)
        if action != "build":
            p.add_argument("--harmony-target", help="Select one authorized HDC test target or @managed")
        if action == "stop":
            continue
        p.add_argument("--profile", choices=("xcode", "bazel"), default="xcode", help="iOS build profile")
        p.add_argument(
            "--offline",
            action="store_true",
            help="Require the Android Maven snapshot (used automatically if present)",
        )
        p.add_argument("--out", type=Path, help="New output folder outside the project")
        if action != "build":
            p.add_argument(
                "--allow-unsigned-emulator",
                action="store_true",
                help="Permit unsigned debug HAP on explicit loopback emulator",
            )
            p.add_argument(
                "--replace-harmony",
                action="store_true",
                help="Allow updating this app on the selected HarmonyOS test device",
            )
            p.add_argument("--harmony-hap", type=Path, help="Use an existing matching HAP instead of building it")
        p.add_argument(
            "--install-deps", action="store_true", help="Run ohpm install in the trusted Harmony project"
        )
        if action == "verify":
            p.add_argument("--flow", type=Path, help="Use this reviewed JSON flow instead of acceptance.json")
            thresholds(p)
    p = actions.add_parser("compare", help="Compare two or three existing PNG screenshots without any SDK")
    for platform in TARGETS:
        p.add_argument("--" + platform, type=Path)
    p.add_argument("--out", type=Path, help="New evidence directory")
    thresholds(p)


def selection(text):
    values = text.split(",")
    require(
        len(values) == len(set(values)) and set(values) <= TARGETS.keys(),
        "comma-separated platforms (ios,android,harmony)",
    )
    return [p for p in TARGETS if p in values]


def failure(exc):
    if isinstance(exc, Failure):
        phase = "failed" if exc.exit_code == 1 or exc.code == "COMMAND_FAILED" else "blocked"
        return {"phase": phase, "error": exc.public()}
    return {"phase": "blocked", "error": {"code": "IO_ERROR", "message": str(exc)}}


def doctor(selected):
    tools = {"ios": devices.doctor, "android": android.doctor, "harmony": harmony.doctor}
    result = {}
    for p in selected:
        try:
            result[p] = tools[p]()
        except (Failure, OSError) as exc:
            result[p] = {"ready": False, **failure(exc)}
    ready = all(item["ready"] for item in result.values())
    return {"phase": "ready" if ready else "blocked", "ready": ready, "platforms": result}


def project_id(project):
    return digest(str(project.root).encode())[:16]


def run_project(args, project, selected):
    action = args.trio_action
    flow = trio_journey.load_flow(project, args.flow) if action == "verify" else None
    opts = trio_report.settings(args, flow.get("viewport")) if flow else None
    expected = project.require_current() if action != "stop" else None
    if (
        getattr(args, "harmony_hap", None)
        or getattr(args, "allow_unsigned_emulator", False)
        or getattr(args, "replace_harmony", False)
    ):
        require("harmony" in selected and args.harmony_target, "an explicit HarmonyOS target")
    if "harmony" not in selected:
        require(
            not getattr(args, "harmony_target", None) and not getattr(args, "install_deps", False),
            "harmony in --platforms",
        )
    if getattr(args, "out", None):
        dest = args.out.expanduser().resolve()
        require(project.root not in dest.parents and project.root != dest, "output outside the project")
    folder = trio_report.output(args.out) if action != "stop" else None
    if action in ("build", "verify"):
        root = folder / "devices"
    else:
        root = mkdir(mkdir(mkdir(home()) / "trios") / project_id(project))
    done = {"run": "running", "verify": "verified", "build": "built", "stop": "stopped"}[action]
    report = {
        "action": action,
        "name": project.name,
        "bundle": project.bundle,
        "started": now(),
        "platforms": {},
        "phase": "pending",
    }
    if expected:
        report["source"] = expected
    if flow:
        report.update(flow=flow["sha256"], checkpoints=[s["capture"] for s in flow["steps"] if "capture" in s])
    if action == "run":
        report["home"] = str(root)
        report["iosSandbox"] = "trio" if "ios" in selected else None
    for p in selected:
        start = time.monotonic()
        result = {"phase": "pending"}
        report["platforms"][p] = result
        try:
            trio_runner.process(p, project, args, root, folder, expected, flow, result)
        except (Failure, OSError, ValueError) as exc:
            result.update(failure(exc))
        result["durationMs"] = round(1000 * (time.monotonic() - start))
        if folder:
            write_json(folder / "report.json", report)
    phases = {r["phase"] for r in report["platforms"].values()}
    report["phase"] = "failed" if "failed" in phases else "blocked" if phases - {done, "skipped"} else done
    if folder is None:
        return report
    try:
        if flow:
            trio_report.compare_pairs(report, folder, opts)
        if expected != project.require_current() or flow and flow != trio_journey.load_flow(project, args.flow):
            raise Failure("PROJECT_CHANGED", "The shared page or flow changed during this run.", 1)
    except (Failure, OSError, ValueError) as exc:
        report.update(failure(exc))
    return trio_report.finish(report, folder)


def handle(args):
    action = args.trio_action
    if action == "new":
        return generate(args.directory, args.name, args.bundle, args.template)
    if action == "compare":
        return trio_report.compare_files(args)
    if action == "doctor":
        return doctor(selection(args.platforms))
    project = Project.load(args.directory)
    with locked("trio-job-" + project_id(project)):
        if action in ("sync", "check"):
            return project.sync(check=action == "check")
        return run_project(args, project, selection(args.platforms))
