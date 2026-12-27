"""Resolve a project once at provisioning. A remote caller cannot change its build recipe."""

import hashlib
import os
import re
from pathlib import Path

from .common import home, mkdir, parse_json, run
from .devices import path_for
from .errors import Failure, require

MANIFEST = "simharbor.json"
EXCLUDES = (
    ".git",
    ".svn",
    ".DS_Store",
    "xcuserdata",
    "DerivedData",
    ".simharbor",
    ".tools",
    ".touchrig",
    ".build",
    ".env",
    ".env.*",
    "*.mobileprovision",
    "*.p12",
    "*.p8",
    "*.key",
    ".ssh",
    ".aws",
    "__pycache__",
    ".venv",
    ".swiftpm/configuration/registries.json",
    "/bazel-*",
    "/build",
)
LABEL = re.compile(r"//[A-Za-z0-9_./+-]*(?::[A-Za-z0-9_./+-]+)?")
BUNDLE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,254}")


def inside(root, relative, suffixes=None):
    require(
        type(relative) is str
        and relative
        and not Path(relative).is_absolute()
        and ".." not in Path(relative).parts
        and "\0" not in relative,
        "project-relative path",
    )
    resolved = (root / relative).resolve()
    require(root in resolved.parents, "path outside project")
    if suffixes:
        require(resolved.suffix in suffixes, "path extension")
    return resolved


def _strings(items, name):
    require(type(items) is list and all(type(i) is str and "\0" not in i for i in items), name)
    return items


def validate_profile(root, recipe):
    require(type(recipe) is dict, "profile")
    kind = recipe.get("kind")
    if kind == "xcode":
        require(set(recipe) <= {"kind", "path", "scheme", "configuration", "flags"}, "Xcode profile")
        path = inside(root, recipe.get("path"), (".xcodeproj", ".xcworkspace"))
        require(path.is_dir(), "Xcode project or workspace")
        for key in ("scheme", "configuration"):
            value = recipe.get(key, "Debug" if key == "configuration" else None)
            require(
                isinstance(value, str) and value.strip() and value.isprintable() and not value.startswith("-"),
                key,
            )
    elif kind == "bazel":
        require(set(recipe) <= {"kind", "target", "tests", "flags"}, "Bazel profile")
        for label in [recipe.get("target"), *_strings(recipe.get("tests", []), "tests")]:
            require(
                type(label) is str and LABEL.fullmatch(label) and ".." not in label and label != "//",
                "Bazel target",
            )
        require(
            any((root / path).is_file() for path in ("MODULE.bazel", "WORKSPACE", "WORKSPACE.bazel")),
            "Bazel workspace",
        )
    else:
        raise Failure("INVALID_PROJECT", "Choose an xcode or bazel profile.")
    _strings(recipe.get("flags", []), "build flags")


def manifest(root, project=None, scheme=None, target=None):
    if target:
        return {"version": 1, "default": "bazel", "profiles": {"bazel": {"kind": "bazel", "target": target}}}
    if project is None:
        candidates = sorted(root.glob("*.xcworkspace")) or sorted(root.glob("*.xcodeproj"))
        if len(candidates) != 1:
            raise Failure(
                "PROJECT_AMBIGUOUS",
                "Pass an .xcodeproj/.xcworkspace, a --bazel target, or a simharbor.json file.",
            )
        project = candidates[0]
    return {
        "version": 1,
        "default": "xcode",
        "profiles": {
            "xcode": {
                "kind": "xcode",
                "path": project.relative_to(root).as_posix(),
                "scheme": scheme or project.stem,
            }
        },
    }


def check_project_location(root):
    data = home()
    require(root != Path("/") and root != Path.home(), "project root")
    require(root != data and root not in data.parents and data not in root.parents, "project / sandbox overlap")


def configure(project=None, *, profile=None, scheme=None, target=None, mode="mirror", app=None, touchrig=None):
    require(mode in ("mirror", "copy", "live"), "source mode")
    if app:
        require(not (project or profile or scheme or target), "app and project are mutually exclusive")
        package = Path(app).expanduser().resolve()
        require(package.exists() and package.suffix in (".ipa", ".app", ".zip"), "simulator package")
        return {"kind": "app", "app": str(package), "touchrig": touchrig or []}
    if project is None and not (profile or scheme or target):
        return {"kind": "device", "touchrig": touchrig or []}
    source = Path(project or ".").expanduser().resolve()
    explicit = source if source.suffix in (".xcworkspace", ".xcodeproj") else None
    root = source.parent if explicit else source
    require(root.is_dir(), "project root")
    check_project_location(root)
    config_file = root / MANIFEST
    if config_file.is_file() and not explicit and not target:
        config = parse_json(config_file.read_bytes())
    else:
        config = manifest(root, explicit, scheme, target)
    require(
        type(config) is dict
        and type(config.get("version")) is int
        and config["version"] == 1
        and set(config) <= {"version", "profiles", "default", "touchrig", "bundleId", "exclude"},
        MANIFEST,
    )
    profiles = config.get("profiles")
    require(type(profiles) is dict and profiles, "profiles")
    chosen = profile or config.get("default") or next(iter(profiles))
    require(type(chosen) is str and chosen in profiles, "profile name")
    for name, recipe in profiles.items():
        require(re.fullmatch("[A-Za-z0-9_-]{1,48}", name), "profile name")
        validate_profile(root, recipe)
    recipe = profiles[chosen].copy()
    if scheme:
        require(recipe["kind"] == "xcode", "scheme")
        recipe["scheme"] = scheme
        validate_profile(root, recipe)
    plugins = config.get("touchrig", []) if touchrig is None else touchrig
    require(set(_strings(plugins, "touchrig")) <= {"runtime", "gatt"}, "touchrig providers")
    bundle = config.get("bundleId")
    require(bundle is None or isinstance(bundle, str) and BUNDLE.fullmatch(bundle), "bundleId")
    return {
        **recipe,
        "source": str(root),
        "mode": mode,
        "profile": chosen,
        "bundleId": bundle,
        "touchrig": plugins,
        "exclude": _strings(config.get("exclude", []), "exclude"),
    }


def workspace(state):
    cfg = state["config"]
    if cfg.get("mode") == "live":
        return Path(cfg["source"])
    return path_for(state["name"]) / "work"


def prepare(state):
    cfg = state["config"]
    dest = workspace(state)
    if cfg.get("mode") not in ("mirror", "copy"):
        return dest
    if cfg["mode"] == "copy" and dest.is_dir():
        require(not dest.is_symlink(), "workspace")
        return dest
    return copy_source(Path(cfg["source"]), dest, cfg)


def copy_source(source, dest, cfg):
    require(source.is_dir() and source.resolve() == source, "original source path")
    # A copy belongs to the agent and is never overwritten by later builds.
    target = dest if cfg["mode"] == "mirror" else dest.with_name(".initial-copy")
    mkdir(target)
    excludes = [f"--exclude={item}" for item in (*EXCLUDES, *cfg.get("exclude", []))]
    run(
        ["rsync", "-rltp", "--safe-links", "--delete", "--checksum", *excludes, "--", f"{source}/", f"{target}/"],
        timeout=480,
    )
    if target != dest:
        target.rename(dest)
    return dest


def source_directory(name):
    return (
        name not in EXCLUDES
        and not name.startswith("bazel-")
        and name not in ("node_modules", "build", ".gradle", "Pods")
    )


def source_files(root):
    """Fingerprint project inputs for evidence. Bazel still computes its own action keys."""
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if source_directory(d))
        for name in sorted(files):
            path = Path(base) / name
            if name in EXCLUDES or path.is_symlink() or not path.is_file() or name.startswith(".env"):
                continue
            yield path


def content_digest(path):
    part = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            part.update(block)
    return part.digest()


def fingerprint(root):
    digest = hashlib.sha256()
    for path in source_files(root):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(content_digest(path))
    return digest.hexdigest()
