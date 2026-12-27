"""Local HarmonyOS command-line tools and trusted Hvigor projects."""

import hashlib
import io
import os
import re
import secrets
import shutil
import zipfile
import zlib
from pathlib import Path

from . import mobile_tools
from .common import atomic, home, mkdir, parse_json, run
from .errors import Failure, require

ROOT = Path(__file__).resolve().parents[1]


def check_bundle(value):
    require(
        isinstance(value, str)
        and 7 <= len(value) <= 128
        and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*(?:\.[a-zA-Z0-9][a-zA-Z0-9_]*){2,}", value)
        and all(not segment.endswith("_") for segment in value.split(".")),
        "HarmonyOS bundle name",
    )


def artifacts():
    return mkdir(mkdir(mkdir(home()) / "harmony") / "artifacts")


def tools(*, extra_roots=()):
    """Inspect files only. Even listing targets can start an HDC server."""
    custom = os.environ.get("SIMHARBOR_HARMONY_TOOLS")
    sdk_env = os.environ.get("DEVECO_SDK_HOME")
    roots = (
        [Path(custom).expanduser()]
        if custom
        else [
            *(base / "command-line-tools" for base in mobile_tools.harmony_roots()),
            *extra_roots,
            Path("/Applications/DevEco-Studio.app/Contents"),
            Path("/Applications/DevEco Studio.app/Contents"),
        ]
    )
    if sdk_env and not custom:
        roots.insert(0, Path(sdk_env).expanduser().parent)
    if not custom:
        for tool in ("hvigorw", "ohpm"):
            executable = shutil.which(tool)
            if executable:
                roots.append(Path(executable).absolute().parent.parent)
    sdks = [Path(sdk_env).expanduser()] if sdk_env else [root / "sdk" for root in roots]
    sdk = next((s.resolve() for s in sdks if (s / "default/openharmony/ets").is_dir()), None)

    def locate(tool, key, *paths, search_path=True):
        override = os.environ.get(key)
        if override:
            candidates = [Path(override).expanduser()]
        else:
            candidates = list(paths)
            if search_path:
                for root in roots:
                    candidates.extend(
                        [root / "bin" / tool, root / "tools" / tool.removesuffix("w") / "bin" / tool]
                    )
                on_path = shutil.which(tool)
                if on_path:
                    candidates.append(Path(on_path))
        for candidate in candidates:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate.absolute())
        return None

    hdc_dirs = [Path(os.environ["HDC_HOME"]).expanduser()] if os.environ.get("HDC_HOME") else []
    if sdk:
        hdc_dirs.append(sdk / "default/openharmony/toolchains")
    # A case-insensitive search for Emulator on PATH can select the Android emulator on macOS.
    emulators = [root / subdir / "Emulator" for root in roots for subdir in ("emulator", "tools/emulator")]
    return {
        "sdk": str(sdk) if sdk else None,
        "hdc": locate("hdc", "HDC", *(folder / "hdc" for folder in hdc_dirs)),
        "hvigorw": locate("hvigorw", "HVIGORW"),
        "ohpm": locate("ohpm", "OHPM"),
        "emulator": locate("Emulator", "HARMONY_EMULATOR", *emulators, search_path=False),
        "devecocli": locate("devecocli", "DEVECO_CLI"),
    }


def doctor():
    paths = tools()
    missing = [name for name in ("sdk", "hdc", "hvigorw", "ohpm") if not paths[name]]
    return {
        "ready": not missing,
        "tools": paths,
        "missing": missing,
        "buildReady": bool(paths["hvigorw"] and paths["sdk"]),
        "hdcAvailable": bool(paths["hdc"]),
    }


def inspect_hap(path):
    """Read the binary's own Stage manifest without extracting any archive member."""
    require(
        path.suffix.lower() == ".hap"
        and not path.is_symlink()
        and path.is_file()
        and 0 < path.stat().st_size <= 512 * 1024**2,
        "local HAP up to 512 MiB",
    )
    data = path.read_bytes()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = [i for i in archive.infolist() if i.filename == "module.json"]
            if len(entries) != 1 or entries[0].file_size > 2**20:
                raise ValueError
            manifest = parse_json(archive.read(entries[0]))
            bundle = manifest["app"]["bundleName"]
            module = manifest["module"]["name"]
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, KeyError, TypeError, ValueError, Failure):
        raise Failure("INVALID_HAP", "Expected a Stage HAP with one readable module.json.") from None
    check_bundle(bundle)
    require(isinstance(module, str) and re.fullmatch(r"[\w-]+", module), "HAP module")
    return data, {"bundle": bundle, "module": module, "sha256": hashlib.sha256(data).hexdigest()}


def build(
    project: Path, module="entry", product="default", target="default", install_deps=False, *, progress=None
):
    """Build a trusted module. A successful but stale or ambiguous output is not an artifact."""
    project = Path(project).expanduser().resolve()
    for key in (module, product, target):
        require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,79}", key), "module, product or target")
    module_dir = project / module
    require(
        (project / "build-profile.json5").is_file()
        and (project / "hvigorfile.ts").is_file()
        and not module_dir.is_symlink()
        and (module_dir / "src/main/module.json5").is_file(),
        "Stage project and module",
    )
    paths = tools()
    for key in ["hvigorw", "sdk"] + (["ohpm"] if install_deps else []):
        if not paths[key]:
            raise Failure("TOOL_MISSING", f"Missing {key}. Check harbor harmony doctor.", 3)
    env = {"DEVECO_SDK_HOME": paths["sdk"]}
    env["PATH"] = os.pathsep.join(
        [str(Path(paths[k]).parent) for k in ("hvigorw", "ohpm") if paths[k]] + [os.getenv("PATH", "")]
    )
    folder = mkdir(artifacts() / secrets.token_hex(10))
    if install_deps:
        if progress:
            progress("dependencies")
        for directory, label in ((project, "root"), (module_dir, "module")):
            try:
                run([paths["ohpm"], "install"], cwd=directory, env=env, log=folder / f"{label}.log", timeout=300)
            except Failure as exc:
                exc.details["stage"] = "dependencies"
                raise
    if progress:
        progress("build")
    output = module_dir / "build" / product / "outputs" / target

    def outputs():
        require(output.resolve() == output, "in-project HAP output directory")
        return {p: p.stat() for p in output.glob("*.hap") if p.is_file() and not p.is_symlink()}

    previous = outputs()
    log = folder / "hvigor.log"
    run(
        [
            paths["hvigorw"],
            "assembleHap",
            "--mode",
            "module",
            "-p",
            f"module={module}@{target}",
            "-p",
            f"product={product}",
            "-p",
            "buildMode=debug",
            "--no-incremental",
            "--no-daemon",
        ],
        cwd=project,
        env=env,
        timeout=600,
        log=log,
    )
    produced = [
        p for p, stat in outputs().items() if p not in previous or stat.st_ctime_ns != previous[p].st_ctime_ns
    ]
    signed = [p for p in produced if p.name.endswith("-signed.hap")]
    choices = signed or produced
    if len(choices) != 1:
        raise Failure("BUILD_OUTPUT", "Expected one fresh debug HAP. Check the build log.", 3, log=str(log))
    source = choices[0]
    data, info = inspect_hap(source)
    require(info["module"] == module, "built module name")
    dest = folder / source.name
    atomic(dest, data, exclusive=True)
    return {
        **info,
        "hap": str(dest),
        "log": str(log),
        "variant": "signed" if signed else "unsigned" if source.name.endswith("-unsigned.hap") else "unknown",
    }
