"""Attach the selected native worker to a fresh materialization, never to a live branch."""

import os
import shutil
import tempfile
import time
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path

from .common import checked_name, encode, home, locked, mkdir
from .errors import Failure, require
from .workspace_compute import millis
from .workspace_store import relative

_observer = ContextVar("native_progress", default=None)
_phase = ContextVar("native_phase", default=None)
_lease_check = ContextVar("native_lease_check", default=None)


@contextmanager
def observe_stages(callback, *, check_lease=None):
    """A runner can publish stage names without giving adapters client credentials."""
    token = _observer.set(callback)
    guard = _lease_check.set(check_lease)
    try:
        yield
    finally:
        _lease_check.reset(guard)
        _observer.reset(token)


def progress(name):
    notify = _observer.get()
    if notify:
        notify(name)


@contextmanager
def _slot(directory, names, wait_stage, timeout):
    """Hold one local lock until the caller exits. Never replay the body on BUSY."""
    check = _lease_check.get()
    waiting = False
    deadline = time.monotonic() + timeout
    with ExitStack() as slot:
        while directory:
            if check:
                check()
            for name in names:
                try:
                    slot.enter_context(locked(name, root=Path(directory), timeout=0))
                    break
                except Failure as exc:
                    if exc.code != "BUSY":
                        raise
            else:
                if not waiting:
                    waiting = True
                    progress(wait_stage)
                if time.monotonic() >= deadline:
                    raise Failure("BUSY", "Timed out waiting for local device capacity.", 3, stage=wait_stage)
                time.sleep(0.25)
                continue
            break
        if waiting:
            progress("device")
        if check:
            check()
        yield


def device_slot():
    """Keep a device slot from provisioning through teardown, including failing runs."""
    limit = os.getenv("SIMHARBOR_DEVICE_LIMIT", "3")
    require(limit in ("1", "2", "3"), "one to three native device slots")
    names = tuple(f"mobile-device-{n}" for n in range(int(limit)))
    return _slot(os.getenv("SIMHARBOR_DEVICE_ROOT"), names, "device_wait", 3600)


def boot_slot():
    """Serialize cold boots independently of how many devices can remain live."""
    return _slot(os.getenv("SIMHARBOR_BOOT_ROOT"), ("mobile-boot",), "boot_wait", 900)


def validate(args):
    if args.subdir:
        relative(args.subdir)
    module = getattr(args, "module", None)
    if args.platform == "ios":
        require(
            not args.package and not args.offline and module is None,
            "Android-only package, module and offline options",
        )
        if args.keep:
            checked_name(args.keep)
    else:
        require(not args.profile and not args.keep and args.package, "Android application ID without iOS options")
        if module is not None:
            from .android_device import MODULE

            require(isinstance(module, str) and MODULE.fullmatch(module), "Android module")
    if getattr(args, "steps", None):
        from .flows import validate_steps

        validate_steps(args.steps, acceptance=True)


def _scenario(args, report, execute):
    if not getattr(args, "steps", None):
        return
    with stage("flow"):
        result = execute(args.steps)
    report["flow"] = {"steps": len(result["steps"]), "assertions": result["assertions"]}


@contextmanager
def stage(name):
    """Report the failing phase without forwarding logs or app contents."""
    progress(name)
    previous = _phase.set(name)
    try:
        yield
    except Failure as exc:
        exc.details.setdefault("stage", name)
        raise
    finally:
        _phase.reset(previous)
    if _phase.get():
        progress(_phase.get())


def _debug(args, device, report, artifacts):
    if not getattr(args, "debug", False):
        return
    from . import cloud_debug, cloud_jobs

    with stage("debug"):
        evidence = (cloud_debug.ios if args.platform == "ios" else cloud_debug.android)(device)
        report["debug"] = cloud_jobs.debug_summary(evidence)
        artifacts["debug.json"] = encode(evidence).encode()


def _confirmed_cursor(snapshot, changes):
    # A full snapshot may outlive the stream's bounded delta history. For
    # consumers of *current state only*, verify the exact snapshot cursor in
    # a second read. Never use this to certify a transition or replay input.
    instance, seq = snapshot.get("processInstance"), snapshot.get("seq")
    if not changes or not instance or type(seq) is not int or seq < 1:
        return False
    cursor = changes({"processInstance": instance, "after": seq, "timeoutMs": 0})
    return (
        cursor.get("processInstance") == instance
        and cursor.get("connected") is True
        and cursor.get("freshness") == "fresh"
        and cursor.get("state") == "connected"
        and cursor.get("gap") is False
        and cursor.get("seq") == cursor.get("nextCursor") == seq
        and cursor.get("events") == []
    )


def observe(report, artifacts, read, *, timeout=15, changes=None):
    # A successful OS launch can precede the SDK hello, especially on cold video imports.
    # Poll observations only. Never re-launch, replay input or substitute cached state.
    start = time.monotonic()
    while True:
        snapshot = read()
        data = snapshot.get("snapshot")
        ready = (
            snapshot.get("freshness") == "fresh"
            and snapshot.get("connected") is True
            and snapshot.get("state") not in ("disconnected", "paused")
            and type(data) is dict
        )
        if ready and (not snapshot.get("gap") or _confirmed_cursor(snapshot, changes)):
            break
        if (
            snapshot.get("state") in ("disconnected", "paused")
            or (snapshot.get("gap") and not changes)
            or time.monotonic() - start >= timeout
        ):
            reason = snapshot.get("staleReason") or snapshot.get("state")
            if reason not in ("resuming", "heartbeat", "mainThread", "waiting", "disconnected", "paused"):
                reason = "no snapshot"
            if snapshot.get("gap"):
                reason = "unconfirmed stream cursor"
            raise Failure(
                "STREAM_UNAVAILABLE",
                f"No fresh SDK state ({reason}). Check the Debug SDK integration.",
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
    if snapshot.get("gap"):
        report["touchrig"]["resynced"] = True


def ios(project, ref, args, report, artifacts):
    with device_slot():
        return _ios(project, ref, args, report, artifacts)


def _ios(project, ref, args, report, artifacts):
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
        with stage("device"), boot_slot():
            session = provision(name, cfg, snapshot=project, identity=ref["runId"])
        with stage("build"):
            result = session.call("run")
        report.update(launched=True, buildId=result["build"]["id"])
        cache = result["build"].get("cache")
        if cfg["kind"] == "bazel" and cache:
            report["cache"] = {key: cache[key] for key in ("diskHits", "remoteHits", "incrementalHits")}
        if getattr(args, "suite", None):
            from . import cloud_cutleaf

            cloud_cutleaf.ios(session, report, artifacts, debug=getattr(args, "debug", False), suite=args.suite)
        else:
            _debug(args, session, report, artifacts)
            _scenario(args, report, lambda steps: session.call("flow", {"steps": steps}))
            if args.touchrig:
                observe(report, artifacts, lambda: session.call("touchrig.stream", {"operation": "snapshot"}))
            shot = session.call("screenshot")
            artifacts["screen.png"] = Path(shot["path"]).read_bytes()
        if args.test:
            with stage("test"):
                # Cutleaf leaves its exported movie open. Hand ownership of the
                # app to XCTest only after collecting evidence and ending playback.
                if getattr(args, "suite", None):
                    session.call("app.terminate")
                report["tests"] = session.call("test")["tests"]
        keep = bool(args.keep)
        report["released"] = not keep
        return time.monotonic()
    finally:
        if not keep and (devices.path_for(name) / "state.json").is_file():
            # Do not touch a pre-existing sandbox when provisioning failed on a name collision.
            if devices.load(name).get("id") == ref["runId"]:
                progress("cleanup")
                manage(name, "rm", discard=True, identity=ref["runId"])


def android_run(project, ref, args, report, artifacts):
    with ExitStack() as slots:
        return _android_run(project, ref, args, report, artifacts, slots)


def _android_run(project, ref, args, report, artifacts, slots):
    from . import android, android_apk, android_touchrig
    from .android_device import Device

    # Keep registration recoverable in the event that the emulator cannot shut down.
    root = mkdir(mkdir(home() / "compute") / ref["runId"])
    device = Device(root)
    try:
        device.create(project, args.package, module=getattr(args, "module", None) or "app")
        if args.touchrig:
            android_touchrig.set_enabled(device, True)
        with stage("build"):
            build = android.build(device, offline=args.offline)
        report.update(builder="gradle", apkSha256=build["sha256"])
        if args.test:
            with stage("test"):
                report["tests"] = android.build(device, test=True, offline=args.offline)["summary"]
        slots.enter_context(device_slot())
        with stage("device"), boot_slot():
            device.boot()
        with stage("install"):
            android_apk.install(device, build["apk"])
        with stage("launch"):
            android.launch(device)
        report["launched"] = True
        if getattr(args, "suite", None):
            from . import cloud_cutleaf

            cloud_cutleaf.android_run(
                device, report, artifacts, debug=getattr(args, "debug", False), suite=args.suite
            )
        else:
            _debug(args, device, report, artifacts)
            _scenario(args, report, lambda steps: android.run_steps(device, steps))
            if args.touchrig:
                observe(report, artifacts, lambda: android_touchrig.execute(device, "stream.snapshot", {}))
            artifacts["screen.png"] = android.screen(device)
        report["released"] = True
        return time.monotonic()
    finally:
        if device.state:
            progress("cleanup")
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
