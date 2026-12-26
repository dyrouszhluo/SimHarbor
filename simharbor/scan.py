"""Bounded, read-only project discovery. No build, package manager, project import or subprocess."""

import contextlib
import os
import re
import shlex
import stat
from pathlib import Path

from .android_device import MODULE, PACKAGE
from .common import parse_json
from .errors import Failure, require
from .harmony_tools import check_bundle
from .workspace import BUNDLE, LABEL

MAX_DEPTH = 16
MAX_ENTRIES = 12000
MAX_DIRS = 600
MAX_BYTES = 2 * 1024**2
MAX_FILE = 128 * 1024
MAX_PROJECTS = 64
SKIP = set(
    "node_modules Pods Carthage DerivedData build dist out target vendor oh_modules xcuserdata __pycache__ coverage cache archives".split()
)
BAZEL = {"MODULE.bazel", "WORKSPACE", "WORKSPACE.bazel"}
SETTINGS = {"settings.gradle", "settings.gradle.kts"}
BUILD = {"build.gradle", "build.gradle.kts"}
MARKERS = (
    BAZEL
    | SETTINGS
    | BUILD
    | set(
        "package.json pubspec.yaml simharbor.json trio.json BUILD BUILD.bazel build-profile.json5 "
        "app.json5 module.json5 hvigorfile.ts project.pbxproj contents.xcworkspacedata AndroidManifest.xml".split()
    )
)


def register(commands):
    parser = commands.add_parser("scan", help="Inspect project markers without executing project code")
    parser.add_argument("directory", type=Path)


def handle(args):
    return scan(args.directory)


@contextlib.contextmanager
def directory_fd(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def command(*args):
    argv = ["./harbor", *map(str, args)]
    return {"argv": argv, "shell": shlex.join(argv)}


def good_name(value):
    return (
        isinstance(value, str)
        and value.strip()
        and len(value) <= 256
        and value.isprintable()
        and not value.startswith("-")
    )


def strip_comments(source):
    # Consume malformed strings to the line end too, to avoid rescanning each escaped quote.
    tokens = re.compile(
        r"""("{3}|'{3})[\s\S]*?(?:\1|\Z)|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?"""
        r"|//[^\n]*|\#[^\n]*|/\*[\s\S]*?(?:\*/|\Z)"
    )
    return tokens.sub(lambda m: m[0] if not m[1] and m[0][0] in "'\"" else " ", source)


def strings(items):
    return isinstance(items, list) and all(isinstance(i, str) and "\0" not in i for i in items)


def bazel_label(label):
    return good_name(label) and LABEL.fullmatch(label) and ".." not in label and label != "//"


def stage_fields(source, key):
    # Parse the common JSON5 subset, ignoring nested fields like abilities[].name.
    text = strip_comments(source)
    text = re.sub(r"([,{])\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*:", r'\1"\2":', text)
    text = re.sub(r"'([^'\\\n]*)'", r'"\1"', text)
    try:
        doc = parse_json(re.sub(r",\s*([}\]])", r"\1", text))
        if isinstance(doc, dict) and isinstance(doc.get(key), dict):
            return doc[key]
    except Failure:
        pass
    return {}


class Inventory:
    def __init__(self, root, fd):
        self.root = root
        self.fd = fd
        self.files = set()
        self.projects = []
        self.frameworks = []
        self.warnings = []
        self.truncated = False
        self.entries = self.directories = self.bytes = 0
        self.cache = {}

    def warn(self, message):
        if message not in self.warnings and len(self.warnings) < 20:
            self.warnings.append(message)

    def walk(self, fd, relative):
        if self.directories >= MAX_DIRS or len(relative.parts) > MAX_DEPTH:
            self.truncated = True
            return
        self.directories += 1
        with os.scandir(fd) as entries:
            for entry in entries:
                if self.entries >= MAX_ENTRIES:
                    self.truncated = True
                    return
                self.entries += 1
                name = entry.name
                if name.startswith((".", "bazel-")) or name in SKIP or not name.isprintable():
                    continue
                path = relative / name
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if name.endswith((".app", ".framework", ".xcframework", ".dSYM")) or (
                            relative.suffix == ".xcodeproj" and name == "project.xcworkspace"
                        ):
                            continue
                        with directory_fd(fd, name) as child:
                            self.walk(child, path)
                    elif (name in MARKERS or name.endswith(".xcscheme")) and entry.is_file(follow_symlinks=False):
                        self.files.add(path)
                except OSError:
                    self.truncated = True
                    self.warn(f"Cannot inspect {path}.")

    def read(self, path):
        if path in self.cache:
            return self.cache[path]
        value = ""
        try:
            # Open every component relative to a held directory, including after a rename race.
            with contextlib.ExitStack() as stack:
                parent = self.fd
                for name in path.parts[:-1]:
                    parent = stack.enter_context(directory_fd(parent, name))
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                stream = stack.enter_context(os.fdopen(fd, "rb"))
                info = os.fstat(fd)
                limit = min(MAX_FILE, MAX_BYTES - self.bytes)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
                    raise ValueError
                data = stream.read(limit + 1)
                if len(data) > limit:
                    raise ValueError
                self.bytes += len(data)
                value = data.decode("utf-8-sig")
        except (ValueError, OSError):
            self.truncated = True
            self.warn(f"Unreadable or oversized metadata: {path}.")
        self.cache[path] = value
        return value

    def json(self, path):
        try:
            value = parse_json(self.read(path))
            if isinstance(value, dict):
                return value
        except Failure:
            pass
        self.warn(f"Invalid JSON object: {path}.")
        return {}

    def add(self, platform, kind, root, evidence, missing, commands, **fields):
        if len(self.projects) >= MAX_PROJECTS:
            self.truncated = True
            return
        self.projects.append(
            dict(
                platform=platform,
                kind=kind,
                root=str(root),
                evidence=list(map(str, evidence)),
                missing=missing,
                commands=[] if missing else commands,
                **fields,
            )
        )

    def ios(self, kind, root, evidence, missing, **fields):
        name = f"imported-{len(self.projects) + 1}"
        selector = "profile" if "profile" in fields else "target" if kind == "bazel" else "scheme"
        source = evidence[0] if selector == "scheme" else root
        option = "--bazel" if selector == "target" else "--" + selector
        bind = command(
            "up", name, "--project", self.root / source, option, fields.get(selector), "--mode", "copy"
        )
        commands = [bind, command("run", name)]
        self.add("ios", kind, root, evidence, missing, commands, **fields)

    def profiles(self, path):
        cfg = self.json(path)
        root = path.parent
        profiles = cfg.get("profiles")
        bundle = cfg.get("bundleId")
        plugins = cfg.get("touchrig", [])
        valid = (
            set(cfg) <= {"version", "profiles", "default", "touchrig", "bundleId", "exclude"}
            and strings(cfg.get("exclude", []))
            and strings(plugins)
            and set(plugins) <= {"runtime", "gatt"}
            and (bundle is None or isinstance(bundle, str) and BUNDLE.fullmatch(bundle))
            and type(cfg.get("version")) is int
            and cfg["version"] == 1
            and isinstance(profiles, dict)
            and bool(profiles)
        )
        if not valid or "default" in cfg and cfg["default"] not in list(profiles):
            self.ios("manifest", root, [path], ["simharbor.json"])
            return
        # A broken sibling profile also prevents workspace.configure from provisioning this root.
        found = []
        for key, recipe in profiles.items():
            if not re.fullmatch("[A-Za-z0-9_][A-Za-z0-9_-]{0,47}", key) or not isinstance(recipe, dict):
                break
            if not strings(recipe.get("flags", [])):
                break
            kind = recipe.get("kind")
            if kind == "xcode":
                if not set(recipe) <= {"kind", "path", "scheme", "configuration", "flags"} or not good_name(
                    recipe.get("configuration", "Debug")
                ):
                    break
                target = recipe.get("path")
                if not good_name(target) or Path(target).is_absolute() or ".." in Path(target).parts:
                    break
                marker = root / target
                scheme = recipe.get("scheme")
                if not good_name(scheme) or marker not in self.xcode:
                    break
                found.append((key, kind, marker, {"scheme": scheme}))
            elif kind == "bazel":
                label = recipe.get("target")
                tests = recipe.get("tests", [])
                if (
                    not set(recipe) <= {"kind", "target", "tests", "flags"}
                    or root not in self.bazel
                    or not strings(tests)
                    or not all(map(bazel_label, [label, *tests]))
                ):
                    break
                found.append((key, kind, self.bazel[root], {"target": label}))
            else:
                break
        if len(found) != len(profiles):
            self.ios("manifest", root, [path], ["valid profiles and local project markers"])
            return
        for key, kind, marker, details in found:
            self.ios(kind, root, [path, marker], [], profile=key, **details)

    def xcode_projects(self):
        schemes = {}
        for path in sorted(self.files):
            if (
                path.suffix == ".xcscheme"
                and path.parent.parts[-2:] == ("xcshareddata", "xcschemes")
                and good_name(path.stem)
            ):
                schemes.setdefault(path.parents[2], []).append(path)
        for project in sorted(self.xcode):
            if project.parent / "simharbor.json" in self.files:
                continue
            options = schemes.get(project, [])
            if not options:
                self.ios("xcode", project.parent, [project], ["shared scheme"])
            for source in options:
                self.ios("xcode", project.parent, [project, source], [], scheme=source.stem)

    def bazel_targets(self):
        targets = {root: [] for root in self.bazel if root / "simharbor.json" not in self.files}
        for path in sorted(self.files):
            if path.name not in ("BUILD", "BUILD.bazel"):
                continue
            root = next((p for p in path.parents if p in self.bazel), None)
            if root not in targets:
                continue
            prefix = path.parent.relative_to(root).as_posix()
            source = strip_comments(self.read(path))
            for _, name in re.findall(
                r"""(?m)^[ \t]*ios_application\s*\(\s*name\s*=\s*(["'])([\w.+-]+)\1\s*[,)]""", source
            ):
                label = "//" + ("" if prefix == "." else prefix) + ":" + name
                if bazel_label(label):
                    targets[root].append((path, label))
        for root, items in targets.items():
            if not items:
                self.ios("bazel", root, [self.bazel[root]], ["ios_application label"])
            for path, label in items:
                self.ios("bazel", root, [self.bazel[root], path], [], target=label)

    def android(self, settings, modules):
        root = settings.parent
        if all(root / key in self.files for key in SETTINGS):
            if settings.name == "settings.gradle":
                self.add(
                    "android",
                    "gradle",
                    root,
                    [root / key for key in sorted(SETTINGS)],
                    ["one Gradle settings file"],
                    [],
                )
            return
        config = strip_comments(self.read(settings))
        included = set()
        for args, line in re.findall(r"(?m)^[ \t]*include\b[ \t]*(?:\(([^()]*)\)|([^();\n]+))", config):
            for arg in (args or line).split(","):
                match = re.fullmatch(r"""(["']):?([:\w-]+)\1""", arg.strip())
                if match:
                    included.add(match[2])
        apps = 0
        for path in modules:
            source = strip_comments(self.read(path))
            if not re.search(
                r"""["']com\.android\.application["']|alias\s*\(\s*libs\.plugins\.android\.application\s*\)|\bapplicationId\b""",
                source,
            ):
                continue
            apps += 1
            module = path.parent.name
            missing = []
            if all(path.parent / key in self.files for key in BUILD):
                missing.append("one module build script")
            if not MODULE.fullmatch(module) or module not in included or re.search(r"\.projectDir\s*=", config):
                missing.append("included top-level module")
            value = re.search(
                r"""(?:^|[;{\n])[ \t]*applicationId\s*(?:=\s*|\(\s*)?(["'])([\w.]{1,255})\1"""
                r"(?:[ \t]*\))?[ \t]*(?=[;\n}]|$)",
                source,
            )
            package = value[2] if value and PACKAGE.fullmatch(value[2]) else None
            if re.findall(r"\b(?:applicationId(?:Suffix)?|productFlavors)\b", source) != ["applicationId"]:
                package = None
            if not package:
                missing.append("debug applicationId")
            commands = [
                command("android", "up", "--project", self.root / root, "--module", module, "--package", package),
                command("android", "run"),
            ]
            self.add(
                "android", "gradle", root, [settings, path], missing, commands, module=module, package=package
            )
        if not apps:
            manifests = [
                root / name.replace(":", "/") / "src/main/AndroidManifest.xml" for name in sorted(included)
            ]
            marker = next((p for p in manifests if p in self.files), None)
            if marker:
                self.add(
                    "android",
                    "gradle",
                    root,
                    [settings, marker],
                    ["top-level application module", "debug applicationId"],
                    [],
                )

    def stage(self, app, modules):
        root = app.parents[1]
        bundle = stage_fields(self.read(app), "app").get("bundleName")
        try:
            check_bundle(bundle)
        except Failure:
            bundle = None
        base = [app, root / "build-profile.json5", root / "hvigorfile.ts"]
        for path in modules or [None]:
            missing = [str(p.relative_to(root)) for p in base if p not in self.files]
            module = None
            if path:
                data = stage_fields(self.read(path), "module")
                module = data.get("name")
                if (
                    data.get("type") not in ("entry", "feature")
                    or module != path.parents[2].name
                    or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,79}", module)
                ):
                    module = None
            if not module:
                missing.append("Stage application module")
            if not bundle:
                missing.append("bundleName")
            evidence = [p for p in [*base, path] if p in self.files]
            self.add(
                "harmony",
                "stage",
                root,
                evidence,
                missing,
                [command("harmony", "build", "--project", self.root / root, "--module", module)],
                module=module,
                bundle=bundle,
            )

    def framework(self, path):
        root = path.parent
        if path.name == "pubspec.yaml":
            if not re.search(r"(?m)^[ \t]*sdk:\s*flutter\b", self.read(path)):
                return
            name = "Flutter"
        else:
            data = self.json(path)
            deps = set()
            for section in ("dependencies", "devDependencies"):
                if isinstance(data.get(section), dict):
                    deps.update(data[section])
            name = "Expo" if "expo" in deps else "React Native" if "react-native" in deps else None
            if not name:
                return
        if len(self.frameworks) >= MAX_PROJECTS:
            self.truncated = True
            return
        hosts = [
            folder
            for folder in ("ios", "android")
            if any(p["platform"] == folder and Path(p["root"]) == root / folder for p in self.projects)
        ]
        advice = {
            "Flutter": "Check native hosts and Flutter SDK dependencies.",
            "Expo": "Review the app config and plugins before generating missing native hosts with Expo Prebuild.",
            "React Native": "Check native hosts, JavaScript dependencies, CocoaPods and Metro requirements.",
        }
        self.frameworks.append(
            {
                "name": name,
                "root": str(root),
                "evidence": [str(path)],
                "hosts": hosts,
                "missing": [s for s in ("ios", "android") if s not in hosts],
                "next": advice[name] + " Only native host workflows are supported.",
            }
        )

    def inspect(self):
        self.walk(self.fd, Path())
        paths = sorted(self.files)
        self.xcode = {
            p.parent
            for p in paths
            if (p.name, p.parent.suffix)
            in {("project.pbxproj", ".xcodeproj"), ("contents.xcworkspacedata", ".xcworkspace")}
        }
        self.bazel = {p.parent: p for p in paths if p.name in BAZEL}
        gradle = {}
        stage = {}
        for p in paths:
            if p.name in BUILD and len(p.parts) >= 2:
                gradle.setdefault(p.parent.parent, []).append(p)
            if len(p.parts) >= 4 and p.parts[-3:] == ("src", "main", "module.json5"):
                stage.setdefault(p.parents[3], []).append(p)
            if p.name == "trio.json":
                commands = [command("trio", op, self.root / p.parent) for op in ("check", "build")]
                self.add("trio", "trio", p.parent, [p], [], commands)
            if p.name == "simharbor.json":
                self.profiles(p)
        self.xcode_projects()
        self.bazel_targets()
        for p in paths:
            if p.name in SETTINGS:
                self.android(p, gradle.get(p.parent, []))
            if p.parts[-2:] == ("AppScope", "app.json5"):
                self.stage(p, stage.get(p.parents[1], []))
        for p in paths:
            if p.name in ("pubspec.yaml", "package.json"):
                self.framework(p)
        if not self.projects and not self.frameworks:
            self.warn("No supported markers. Scan a source root containing native projects or build metadata.")
        if self.truncated:
            for project in self.projects:
                project["commands"] = []
            self.warnings.insert(0, "Scan incomplete. Scan a smaller project root before choosing a recipe.")
        return {
            "root": str(self.root),
            "projects": self.projects,
            "frameworks": self.frameworks,
            "warnings": self.warnings,
            "truncated": self.truncated,
            "entries": self.entries,
            "bytesRead": self.bytes,
        }


def scan(directory):
    path = Path("/" + os.path.abspath(os.path.expanduser(directory)).lstrip("/"))
    require(path != Path("/") and path != Path.home() and str(path).isprintable(), "specific project directory")
    with contextlib.ExitStack() as stack:
        fd = stack.enter_context(directory_fd(None, "/"))
        try:
            for part in path.parts[1:]:
                fd = stack.enter_context(directory_fd(fd, part))
        except OSError:
            raise Failure("SCAN_ROOT", "Choose an accessible project directory without symbolic links.") from None
        return Inventory(path, fd).inspect()
