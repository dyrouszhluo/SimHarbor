"""Attach the selected native worker to a fresh materialization, never to a live branch."""

import shutil
import tempfile
import time
from pathlib import Path

from .common import checked_name, encode, home, mkdir
from .errors import Failure, require
from .workspace_compute import millis
from .workspace_store import relative


def validate(args):
    if args.subdir:
        relative(args.subdir)
    if args.platform == "ios":
        require(not args.package and not args.offline, "Android-only package and offline options")
        if args.keep:
            checked_name(args.keep)
    else:
        require(not args.profile and not args.keep and args.package, "Android application ID without iOS options")
    if getattr(args, "steps", None):
        from .flows import validate_steps

        validate_steps(args.steps, acceptance=True)


def _scenario(args, report, execute):
    if not getattr(args, "steps", None):
        return
    result = execute(args.steps)
    report["flow"] = {"steps": len(result["steps"]), "assertions": result["assertions"]}


def observe(report, artifacts, read, *, timeout=15):
    # A successful OS launch can precede the SDK hello, especially on cold video imports.
    # Poll observations only. Never re-launch, replay input or substitute cached state.
    start = time.monotonic()
    while True:
        snapshot = read()
        data = snapshot.get("snapshot")
        if (
            snapshot.get("freshness") == "fresh"
            and snapshot.get("connected")
            and type(data) is dict
            and not snapshot.get("gap")
        ):
            break
        if (
            snapshot.get("state") in ("disconnected", "paused")
            or snapshot.get("gap")
            or time.monotonic() - start >= timeout
        ):
            raise Failure(
                "STREAM_UNAVAILABLE",
                "No fresh SDK state. Check the Debug SDK integration.",
                3,
                stream=snapshot.get("state"),
                freshness=snapshot.get("freshness"),
            )
        time.sleep(0.2)
    # Retain only app-declared state, never credentials, request payloads or raw logs.
    selected = {"route": data.get("route"), "storage": data.get("storage", {})}
    artifacts["touchrig.json"] = encode(selected).encode()
    report["touchrig"] = {
        "fresh": True,
        "seq": snapshot["seq"],
        "fields": sorted(selected["storage"]),
        "waitMs": millis(start),
    }


def ios(project, ref, args, report, artifacts):
    from . import devices
    from .session import manage, provision
    from .workspace import configure

    name = args.keep or ("attach-" + ref["runId"][:16])
    cfg = configure(project, profile=args.profile, mode="copy")
    cfg["workspaceRef"] = ref
    if args.touchrig and "runtime" not in cfg["touchrig"]:
        cfg["touchrig"].append("runtime")
    keep = False
    report.update(box=name, builder=cfg["kind"])
    try:
        session = provision(name, cfg, snapshot=project, identity=ref["runId"])
        result = session.call("run")
        report.update(launched=True, buildId=result["build"]["id"])
        _scenario(args, report, lambda steps: session.call("flow", {"steps": steps}))
        if args.touchrig:
            observe(report, artifacts, lambda: session.call("touchrig.stream", {"operation": "snapshot"}))
        shot = session.call("screenshot")
        artifacts["screen.png"] = Path(shot["path"]).read_bytes()
        if args.test:
            report["tests"] = session.call("test")["tests"]
        keep = bool(args.keep)
        report["released"] = not keep
        return time.monotonic()
    finally:
        if not keep and (devices.path_for(name) / "state.json").is_file():
            # Do not touch a pre-existing sandbox when provisioning failed on a name collision.
            if devices.load(name).get("id") == ref["runId"]:
                manage(name, "rm", discard=True, identity=ref["runId"])


def android_run(project, ref, args, report, artifacts):
    from . import android, android_apk, android_touchrig
    from .android_device import Device

    # Keep registration recoverable in the event that the emulator cannot shut down.
    root = mkdir(mkdir(home() / "compute") / ref["runId"])
    device = Device(root)
    try:
        device.create(project, args.package)
        if args.touchrig:
            android_touchrig.set_enabled(device, True)
        build = android.build(device, offline=args.offline)
        report.update(builder="gradle", apkSha256=build["sha256"])
        if args.test:
            report["tests"] = android.build(device, test=True, offline=args.offline)["summary"]
        device.boot()
        android_apk.install(device, build["apk"])
        android.launch(device)
        report["launched"] = True
        _scenario(args, report, lambda steps: android.run_steps(device, steps))
        if args.touchrig:
            observe(report, artifacts, lambda: android_touchrig.execute(device, "stream.snapshot", {}))
        artifacts["screen.png"] = android.screen(device)
        report["released"] = True
        return time.monotonic()
    finally:
        if device.state:
            device.down(remove=True)
        shutil.rmtree(root)


def run(branch, revision, args, job):
    ref = {"name": branch.name, "revision": revision, "runId": job, "subdir": args.subdir}
    artifacts = {}
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="simharbor-native-") as stage:
        root = Path(stage).resolve()
        branch.materialize(root, revision)
        project = root / args.subdir
        require(project.is_dir(), "project directory in this revision")
        report = {"materializeMs": millis(start), "phase": "completed"}
        ended = (ios if args.platform == "ios" else android_run)(project, ref, args, report, artifacts)
    return report, artifacts, ended
