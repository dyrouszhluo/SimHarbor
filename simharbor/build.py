"""Simulator products and per-attempt build receipts for Xcode, Bazel and prebuilt apps."""

import platform
import plistlib
import re
import shutil
import stat
import time
import uuid
import zipfile
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

from .common import home, mkdir, now, parse_json, run, tail, write_json
from .devices import path_for, save
from .errors import Failure, require
from .touchrig.reports import redact
from .workspace import BUNDLE, fingerprint, prepare, workspace


def product_info(app, expected=None):
    try:
        info = plistlib.loads((app / "Info.plist").read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        raise Failure("INVALID_APP", "An .app with a readable Info.plist is required.") from None
    bundle, executable = info.get("CFBundleIdentifier"), info.get("CFBundleExecutable")
    require(isinstance(bundle, str) and BUNDLE.fullmatch(bundle), "app bundle ID")
    require(
        isinstance(executable, str)
        and Path(executable).name == executable
        and executable not in ("", ".", "..")
        and (app / executable).is_file(),
        "app executable",
    )
    if expected and bundle != expected:
        raise Failure("BUNDLE_MISMATCH", f"Expected {expected}, got {bundle}.")
    if (
        "iPhoneSimulator" not in info.get("CFBundleSupportedPlatforms", [])
        and info.get("DTPlatformName") != "iphonesimulator"
    ):
        platform_type = run(["xcrun", "vtool", "-show-build", app / executable], check=False)
        if not platform_type or "IOSSIMULATOR" not in platform_type:
            raise Failure(
                "DEVICE_BUILD", "This is not an iOS Simulator build. Build with the iphonesimulator SDK."
            )
    return {"bundleId": bundle, "executable": executable, "name": info.get("CFBundleDisplayName") or app.stem}


def unpack(archive, destination):
    """Extract exactly one simulator bundle to a new directory. Never follow archive links."""
    try:
        with zipfile.ZipFile(archive) as zip_file:
            members = zip_file.infolist()
            require(len(members) <= 100000 and sum(m.file_size for m in members) <= 3 * 1024**3, "archive size")
            roots = set()
            for entry in members:
                path = PurePosixPath(entry.filename)
                require(
                    not path.is_absolute()
                    and ".." not in path.parts
                    and "\\" not in entry.filename
                    and not stat.S_ISLNK(entry.external_attr >> 16),
                    "unsafe archive entry",
                )
                if (
                    path.name == "Info.plist"
                    and path.parent.suffix == ".app"
                    and path.parent.parent.as_posix() in (".", "Payload")
                ):
                    roots.add(path.parent)
            require(len(roots) == 1, "exactly one top-level .app in .ipa/.zip")
            source = roots.pop()
            app = destination / source.name
            app.mkdir()
            for entry in members:
                path = PurePosixPath(entry.filename)
                if source not in path.parents or entry.is_dir():
                    continue
                output = app / path.relative_to(source)
                output.parent.mkdir(parents=True, exist_ok=True)
                with zip_file.open(entry) as input_file, output.open("xb") as handle:
                    shutil.copyfileobj(input_file, handle)
                output.chmod(0o755 if (entry.external_attr >> 16) & 0o111 else 0o644)
            return app
    except (zipfile.BadZipFile, FileExistsError, RuntimeError):
        raise Failure("INVALID_ARCHIVE", "Unreadable, encrypted or ambiguous app archive.") from None


def image_ids(path):
    listing = run(["xcrun", "dwarfdump", "--uuid", path], check=False) or ""
    return {
        (identity.lower(), arch)
        for identity, arch in re.findall(r"(?m)^UUID: ([0-9a-fA-F-]{36}) \(([^)]+)\)", listing)
    }


def stage_symbols(app, executable, candidates):
    """Only stage a dSYM listed for this product and matching its executable, never by filename alone."""
    bundles = [s for s in candidates if s.suffix == ".dSYM" and s.is_dir() and not s.is_symlink()]
    if not bundles:
        return {"symbolStatus": "unavailable"}
    identities = image_ids(app / executable)
    for bundle in sorted(bundles, key=lambda path: (path.name != app.name + ".dSYM", str(path))):
        dwarf = bundle / "Contents/Resources/DWARF" / executable
        if dwarf.is_file() and not dwarf.is_symlink() and identities.intersection(image_ids(dwarf)):
            target = app.with_suffix(".app.dSYM")
            run(["ditto", bundle, target], timeout=180)
            return {"dsym": str(target), "symbolStatus": "matched"}
    return {"symbolStatus": "unmatched"}


def stage(product, directory, expected=None, symbol_bundles=None):
    if product.suffix == ".app" and product.is_dir():
        app = directory / product.name
        run(["ditto", product, app], timeout=180)
    else:
        require(product.suffix in (".zip", ".ipa") and product.is_file(), "simulator app archive")
        app = unpack(product, directory)
    info = product_info(app, expected)
    staged = {**info, "app": str(app)}
    if symbol_bundles is None:
        symbol_bundles = [product.with_suffix(".app.dSYM")]
    staged.update(stage_symbols(app, info["executable"], symbol_bundles))
    return staged


def _xcode(state, root, output, test):
    cfg = state["config"]
    args = [
        "xcodebuild",
        "-workspace" if cfg["path"].endswith(".xcworkspace") else "-project",
        cfg["path"],
        "-scheme",
        cfg["scheme"],
        "-configuration",
        cfg.get("configuration", "Debug"),
        "-sdk",
        "iphonesimulator",
        "-destination",
        "platform=iOS Simulator,id=" + state["udid"],
        "-derivedDataPath",
        path_for(state["name"]) / "derived",
        *cfg.get("flags", []),
    ]
    log = output / "build.log"
    if test:
        result = output / "tests.xcresult"
        run(
            [*args, "-parallel-testing-enabled", "NO", "-resultBundlePath", result, "test"],
            cwd=root,
            log=log,
            timeout=1800,
        )
        summary = run(["xcrun", "xcresulttool", "get", "test-results", "summary", "--path", result], check=False)
        try:
            metrics = parse_json(summary or "")
        except Failure:
            metrics = None
        fields = ("passedTests", "failedTests", "skippedTests", "totalTestCount")
        if not isinstance(metrics, dict) or not all(
            type(metrics.get(key)) is int and metrics[key] >= 0 for key in fields
        ):
            raise Failure(
                "TEST_RESULTS_UNAVAILABLE",
                "Cannot confirm XCTest counts. Check xcresulttool and the result bundle.",
                3,
                resultBundle=str(result),
            )
        counts = {key: metrics[key] for key in fields}
        if not counts["passedTests"] or counts["failedTests"] or counts["passedTests"] > counts["totalTestCount"]:
            raise Failure(
                "TESTS_INCOMPLETE",
                "XCTest reported no passes, failed tests or inconsistent counts.",
                1,
                resultBundle=str(result),
                tests=counts,
            )
        return None, {"resultBundle": str(result), "tests": counts}
    run([*args, "build"], cwd=root, log=log, timeout=1800)
    settings = parse_json(run([*args, "-showBuildSettings", "-json"], cwd=root, timeout=180))
    candidates = set()
    for item in settings:
        info = item.get("buildSettings", {})
        if info.get("PRODUCT_TYPE") != "com.apple.product-type.application":
            continue
        if cfg.get("bundleId") and info.get("PRODUCT_BUNDLE_IDENTIFIER") != cfg["bundleId"]:
            continue
        path = Path(info["TARGET_BUILD_DIR"]) / info["FULL_PRODUCT_NAME"]
        if path.is_dir():
            candidates.add(path.resolve())
    if len(candidates) != 1:
        raise Failure("PRODUCT_AMBIGUOUS", "Expected one simulator app. Choose the app scheme or set bundleId.")
    return candidates.pop(), {}


def bazel_tool():
    local = Path(__file__).resolve().parent.parent / ".tools/bin/bazelisk"
    command = shutil.which("bazelisk") or shutil.which("bazel") or (str(local) if local.is_file() else None)
    if not command:
        raise Failure("BAZEL_MISSING", "Run ./scripts/setup-bazelisk on the Mac or choose the Xcode profile.", 3)
    return command


_cache_home = ContextVar("simharbor_bazel_cache_home", default=None)


@contextmanager
def retain_bazel_cache():
    """New devices in a trusted local run can keep the caller's cache, never its output base."""
    token = _cache_home.set(_cache_home.get() or home())
    try:
        yield
    finally:
        _cache_home.reset(token)


def bazel_cache():
    return mkdir(mkdir((_cache_home.get() or home()) / "cache") / "bazel")


def bazel_events(path):
    """Read the structured BEP. Internal, incremental, disk and network counts have different meanings."""
    groups = {}
    roots = []
    metrics = {}
    with path.open("rb") as file:
        for line in file:
            event = parse_json(line)
            if "namedSetOfFiles" in event:
                groups[event["id"]["namedSet"]["id"]] = event["namedSetOfFiles"]
            if "completed" in event and event["completed"].get("success"):
                for g in event["completed"].get("outputGroup", []):
                    if g["name"] in ("default", "dsyms"):
                        roots.extend((g["name"], ref["id"]) for ref in g.get("fileSets", []))
            if "buildMetrics" in event:
                summary = event["buildMetrics"].get("actionSummary", {})
                counts = {r["name"]: int(r["count"]) for r in summary.get("runnerCount", [])}
                metrics = {
                    "diskHits": counts.get("disk cache hit", 0),
                    "remoteHits": counts.get("remote cache hit", 0),
                    "incrementalHits": int(summary.get("actionCacheStatistics", {}).get("hits", 0)),
                    "runners": counts,
                }
    visited, products, symbols = set(), set(), set()
    while roots:
        group_name, key = roots.pop()
        if (group_name, key) in visited:
            continue
        visited.add((group_name, key))
        group = groups.get(key, {})
        roots.extend((group_name, ref["id"]) for ref in group.get("fileSets", []))
        for record in group.get("files", []):
            uri = urlparse(record.get("uri", ""))
            if uri.scheme == "file" and uri.netloc in ("", "localhost"):
                candidate = Path(unquote(uri.path))
                bundle = next((p for p in (candidate, *candidate.parents) if p.suffix == ".dSYM"), None)
                if bundle:
                    symbols.add(bundle)
                elif group_name == "default" and candidate.suffix in (".app", ".ipa", ".zip"):
                    products.add(candidate)
    return products, metrics, symbols


def _bazel(state, root, output, test):
    cfg = state["config"]
    if test and not cfg.get("tests"):
        raise Failure("NO_TEST_TARGET", "Set tests to Bazel test labels in the profile, or run a UI scenario.", 3)
    events = output / "events.jsonl"
    cpu = "sim_arm64" if platform.machine() == "arm64" else "x86_64"
    base = path_for(state["name"]) / "bazel"
    args = [
        bazel_tool(),
        "--max_idle_secs=180",
        f"--output_base={base}",
        "test" if test else "build",
        "--compilation_mode=dbg",
        "--ios_multi_cpus=" + cpu,
        *([] if test else ["--apple_generate_dsym", "--output_groups=+dsyms"]),
        *cfg.get("flags", []),
        "--symlink_prefix=/",
        f"--disk_cache={bazel_cache()}",
        f"--build_event_json_file={events}",
        "--remote_download_outputs=toplevel",
        *(cfg["tests"] if test else [cfg["target"]]),
    ]
    run(args, cwd=root, log=output / "build.log", timeout=2400)
    products, cache, symbols = bazel_events(events)
    if test:
        return None, {"cache": cache}
    if len(products) != 1:
        raise Failure("PRODUCT_AMBIGUOUS", "Use a Bazel target producing one simulator .ipa, .zip or .app.")
    return products.pop(), {"cache": cache, "symbolBundles": symbols}


def shutdown_bazel(state):
    base = path_for(state["name"]) / "bazel"
    if state["config"]["kind"] == "bazel" and (base / "server/server.pid.txt").exists():
        run([bazel_tool(), f"--output_base={base}", "shutdown"], cwd=workspace(state), timeout=90)


def diagnostics(log):
    text = tail(log, 48000)
    lines = [
        line[:700]
        for line in text.splitlines()
        if re.search(r"error:|^ERROR:|^fatal |Undefined symbols|^ld: |Test Case .*failed", line, re.I)
    ]
    return redact((lines or text.splitlines()[-6:])[:10])


def build(state, test=False, package=None):
    cfg = state["config"]
    kind = "app" if package else cfg["kind"]
    if kind == "device" or test and kind == "app":
        raise Failure("NO_PROJECT", "Select a source project for this operation.", 3)
    started = time.monotonic()
    attempt = uuid.uuid4().hex
    output = mkdir(path_for(state["name"]) / "artifacts" / attempt)
    info = {
        "id": attempt,
        "kind": kind,
        "operation": "test" if test else "build",
        "started": now(),
        "status": "running",
        "log": str(output / "build.log"),
    }
    state["lastBuild"] = info
    save(state)
    try:
        symbols = None
        if kind == "app":
            product = Path(package or cfg["app"]).expanduser().resolve()
            (output / "build.log").write_text("Staging simulator app.\n")
        else:
            root = prepare(state)
            info["source"] = fingerprint(root)
            product, extra = (_xcode if kind == "xcode" else _bazel)(state, root, output, test)
            symbols = extra.pop("symbolBundles", None)
            info.update(extra)
        if product:
            info.update(stage(product, output, cfg.get("bundleId"), symbols))
            state["product"] = info
        info["status"] = "passed"
        return info
    except BaseException as exc:
        info["status"] = "failed"
        info["diagnostics"] = diagnostics(output / "build.log")
        if isinstance(exc, Failure) and exc.code == "COMMAND_FAILED":
            raise Failure(
                "TEST_FAILED" if test else "BUILD_FAILED",
                "See the attempt diagnostics.",
                1,
                diagnostics=info["diagnostics"],
                attempt=attempt,
                log=info["log"],
            ) from None
        raise
    finally:
        info["durationMs"] = int((time.monotonic() - started) * 1000)
        write_json(output / "receipt.json", info)
        save(state)
