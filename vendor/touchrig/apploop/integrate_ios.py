"""Plan TouchRig kits for an existing Xcode project.

project.pbxproj is only edited when its shape is recognised. `plutil` reads the structure; changes are
single-object text insertions identified by fixed IDs, so they can be removed even after Xcode rewrites
the file. Anything else becomes written manual steps.
"""

import hashlib
import json
from pathlib import Path
import re
import subprocess

from . import integrate_common as common
from .extension_api import Fault

_PACKAGE_DEPENDENCY = re.compile(r'\.package\(\s*url:\s*"[^"]+",\s*exact:\s*"[^"]+"\s*\)')
_ID = re.compile(r"[0-9A-F]{24}")
PRODUCTS = {"diag": "DiagKit", "runtime": "RuntimeKit"}

_BOOTSTRAP = """// Added by TouchRig integrate. Debug builds only.
#if DEBUG
@MainActor
public enum TouchRigRuntime {
    /// Register observations and actions on this instance before `start()`.
    public static let kit = RuntimeKit()

    public static func start() {
        kit.captureNetwork()
        _ = try? kit.startIfEnabled()
    }
}
#endif
"""


def projects(root):
    found = []
    for here, dirs, _ in common.walk(root, 3):
        found += [here / d for d in dirs if d.endswith(".xcodeproj") and (here / d / "project.pbxproj").is_file()]
        dirs[:] = [d for d in dirs if not d.endswith((".xcodeproj", ".xcworkspace"))]
    return sorted(found)


def workspaces(root):
    found = []
    for here, dirs, _ in common.walk(root, 3):
        found += [here / d for d in dirs if d.endswith(".xcworkspace") and not here.name.endswith(".xcodeproj")]
    return sorted(found)


def _load(path):
    result = subprocess.run(["/usr/bin/plutil", "-convert", "json", "-o", "-", str(path)],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    if result.returncode:
        raise Fault("UNSUPPORTED_PROJECT", "plutil could not read project.pbxproj.", 3)
    return json.loads(result.stdout)


def _settings(objects, list_id):
    result = {}
    for config_id in objects.get(list_id, {}).get("buildConfigurations", []):
        config = objects.get(config_id, {})
        result[config.get("name", "")] = (config.get("buildSettings", {}), "baseConfigurationReference" in config)
    return result


def app_targets(root, wanted=None):
    """All iOS application targets as (xcodeproj, data, target id)."""
    found = []
    for project in projects(root):
        common.relative(root, project / "project.pbxproj")
        data = _load(project / "project.pbxproj")
        objects = data.get("objects", {})
        base = _settings(objects, objects.get(data.get("rootObject"), {}).get("buildConfigurationList"))
        for target_id in objects.get(data.get("rootObject"), {}).get("targets", []):
            target = objects.get(target_id, {})
            if (target.get("isa") != "PBXNativeTarget"
                    or target.get("productType") != "com.apple.product-type.application"):
                continue
            own = _settings(objects, target.get("buildConfigurationList"))
            sdks = {s[0].get("SDKROOT") or base.get(n, ({}, False))[0].get("SDKROOT") for n, s in own.items()}
            if sdks and sdks <= {"watchos", "appletvos", "macosx"}:
                continue
            found.append((project, data, target_id))
    if wanted:
        found = [f for f in found if wanted in (f[1]["objects"][f[2]]["name"], _label(root, f))]
    return found


def _label(root, entry):
    project, data, target_id = entry
    return f"{project.relative_to(root).as_posix()}:{data['objects'][target_id]['name']}"


def _sources(root, project, data, target_id):
    """Swift files compiled by the target, from explicit file references and synchronized folders."""
    objects, base = data["objects"], project.parent
    main = objects[data["rootObject"]]["mainGroup"]
    paths = {}

    def visit(node_id, folder, depth=0):
        node = objects.get(node_id, {})
        tree, path = node.get("sourceTree", "<group>"), node.get("path")
        if tree == "SOURCE_ROOT":
            here = base / path if path else base
        elif tree == "<group>":
            here = folder / path if path else folder
        else:
            return
        paths[node_id] = here
        if depth < 32:
            for child in node.get("children", []):
                visit(child, here, depth + 1)

    visit(main, base)
    files = []
    target = objects[target_id]
    for phase_id in target.get("buildPhases", []):
        phase = objects.get(phase_id, {})
        if phase.get("isa") == "PBXSourcesBuildPhase":
            for entry in phase.get("files", []):
                ref = objects.get(entry, {}).get("fileRef")
                if ref in paths:
                    files.append(paths[ref])
    for group_id in target.get("fileSystemSynchronizedGroups", []):
        folder = paths.get(group_id)
        if folder and folder.is_dir() and not folder.is_symlink() and folder.resolve().is_relative_to(root):
            for here, _, names in common.walk(folder):
                files += [here / name for name in names]
    result = []
    for path in files:
        if path.suffix == ".swift" and path.is_file():
            try:
                result.append(common.relative(root, path.resolve()))
            except Fault:
                continue
    return sorted(set(result))


def _import_block(text, masked, kits, nl):
    lines = []
    if "diag" in kits:
        lines.append("import DiagKit")
    if "runtime" in kits:
        lines += ["#if DEBUG", "import RuntimeKit", "#endif"]
    addition = common.block("imports", lines, nl=nl)
    level, anchor, offset = 0, None, 0
    for line in masked.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("#if"):
            level += 1
        elif stripped.startswith("#endif"):
            level -= 1
        elif level == 0 and re.match(r"(?:@[\w()]+\s+)*import\s", stripped):
            anchor = offset
        offset += len(line)
    if anchor is None:
        return addition + text
    return common.insert_after_line(text, anchor, addition)


def _start_lines(kits, other_sdk):
    lines = []
    if "diag" in kits:
        argument = "DiagConfiguration(captureCrashes: false)" if other_sdk else ""
        lines.append(f"_ = try? DiagKit.start({argument})")
    if "runtime" in kits:
        lines += ["#if DEBUG", "TouchRigRuntime.start()", "#endif"]
    return lines


def edit_entry(text, kits, other_sdk):
    """Return the entry file with start calls, or None when its shape is not recognised."""
    nl, masked = common.newline(text), common.mask(text)
    code = _start_lines(kits, other_sdk)
    app = re.search(r"@main\s+(?:\w+\s+)*struct\s+\w+\s*:[^{]*?\bApp\b[^{]*\{", masked)
    delegate = re.search(r"func\s+application\s*\([^{]*?didFinishLaunchingWithOptions[^{]*\{", masked)
    if app:
        opening = app.end() - 1
        closing = common.matching(masked, opening)
        if closing < 0:
            return None
        inits = [m for m in re.finditer(r"\binit\s*[?!]?\s*\(", masked[opening:closing])
                 if masked[opening + m.start() - 1] != "."
                 and common.depth_at(masked, opening, opening + m.start()) == 1]
        indent = re.search(r"\n([ \t]+)\S", masked[opening:closing])
        indent = indent.group(1) if indent else "    "
        if inits:
            found = re.compile(r"init\s*\(\s*\)\s*\{").match(masked, opening + inits[0].start())
            if len(inits) != 1 or not found:
                return None
            body = found.end() - 1
            result = common.insert_in_braces(
                text, body, common.block("start", code, indent * 2, nl=nl))
        else:
            method = ["init() {"] + ["    " + line for line in code] + ["}"]
            result = common.insert_in_braces(text, opening, common.block("start", method, indent, nl=nl))
    elif delegate:
        body = delegate.end() - 1
        line_start = masked.rfind("\n", 0, delegate.start()) + 1
        indent = re.match(r"[ \t]*", masked[line_start:]).group(0) + "    "
        result = common.insert_in_braces(text, body, common.block("start", code, indent, nl=nl))
    else:
        return None
    return _import_block(result, common.mask(result), kits, nl)


def _entry(root, sources):
    swiftui, delegates = [], []
    for rel in sources:
        masked = common.mask(common.read_text(root, rel))
        if re.search(r"@main\s+(?:\w+\s+)*struct\s+\w+\s*:[^{]*?\bApp\b", masked):
            swiftui.append(rel)
        elif re.search(r"func\s+application\s*\([^{]*?didFinishLaunchingWithOptions", masked):
            delegates.append(rel)
    found = swiftui or delegates
    return found[0] if len(found) == 1 else None


def kit_files(kits):
    """Vendored local package: relative path to bytes."""
    files, products, targets, dependencies = {}, [], [], []
    if "diag" in kits:
        source = common.PROVIDERS / "diag-kit" / "ios"
        for path in sorted((source / "Sources" / "DiagKit").iterdir()):
            if path.is_file() and not path.name.startswith("."):
                files[f"Sources/DiagKit/{path.name}"] = path.read_bytes()
        dependencies = _PACKAGE_DEPENDENCY.findall((source / "Package.swift").read_text())
        products.append('.library(name: "DiagKit", targets: ["DiagKit"])')
        targets.append('.target(name: "DiagKit", dependencies: [.product(name: "Recording", package: "KSCrash")], '
                       'resources: [.copy("PrivacyInfo.xcprivacy")])')
    if "runtime" in kits:
        for name in ("RuntimeKit.swift", "RuntimeBridge.swift", "AnimationWatch.swift",
                     "AppInspector.swift", "NetworkCapture.swift"):
            files[f"Sources/RuntimeKit/{name}"] = (common.PROVIDERS / "runtime-kit" / name).read_bytes()
        files["Sources/RuntimeKit/TouchRigRuntime.swift"] = _BOOTSTRAP.encode()
        products.append('.library(name: "RuntimeKit", targets: ["RuntimeKit"])')
        targets.append('.target(name: "RuntimeKit")')
    join = ",\n        ".join
    files["Package.swift"] = (
        "// swift-tools-version:5.9\n// Generated by TouchRig integrate. Removed by `apploop integrate remove`.\n"
        "import PackageDescription\n\nlet package = Package(\n    name: \"TouchRigKits\",\n"
        "    platforms: [.iOS(.v16), .macOS(.v13)],\n"
        f"    products: [\n        {join(products)}\n    ],\n"
        f"    dependencies: [\n        {join(dependencies)}\n    ],\n"
        f"    targets: [\n        {join(targets)}\n    ]\n)\n").encode()
    return files


def _object_id(text, *seed):
    value = hashlib.sha256("|".join(("touchrig",) + seed).encode()).hexdigest()[:24].upper()
    if value in text:
        raise Fault("UNSUPPORTED_PROJECT", "The project already contains TouchRig object IDs.", 3)
    return value


def _object_body(text, object_id):
    """Span of a multi-line object definition."""
    found = re.search(r"^\t\t" + object_id + r"(?: /\*[^\n]*?\*/)? = \{\n.*?^\t\t\};\n", text, re.M | re.S)
    return found.span() if found else None


def _add_to_list(text, object_id, key, entry, before):
    """Append `entry` to the list `key` of one object, creating the list before key `before`."""
    span = _object_body(text, object_id)
    if not span:
        return None
    body = text[span[0]:span[1]]
    found = re.search(r"^\t\t\t" + key + r" = \(\n(?:.*\n)*?(\t\t\t\);\n)", body, re.M)
    if found:
        at = found.start(1)
        body = body[:at] + f"\t\t\t\t{entry},\n" + body[at:]
    else:
        anchor = re.search(r"^\t\t\t(?:" + before + r") = ", body, re.M)
        if not anchor:
            return None
        at = anchor.start()
        body = body[:at] + f"\t\t\t{key} = (\n\t\t\t\t{entry},\n\t\t\t);\n" + body[at:]
    return text[:span[0]] + body + text[span[1]:]


def _add_objects(text, section, lines):
    end = f"/* End {section} section */"
    if end in text:
        at = text.index(end)
        return text[:at] + lines + text[at:]
    found = re.search(r"^\t\};\n\trootObject = ", text, re.M)
    if not found:
        return None
    at = found.start()
    return text[:at] + f"\n/* Begin {section} section */\n{lines}{end}\n" + text[at:]


def edit_project(text, data, target_id, kits):
    """Return (new text, added IDs, created sections, created lists) or None if the shape is unfamiliar."""
    objects = data["objects"]
    target = objects[target_id]
    root_id = data["rootObject"]
    phases = [p for p in target.get("buildPhases", []) if objects.get(p, {}).get("isa") == "PBXFrameworksBuildPhase"]
    if (not str(data.get("objectVersion", "")).isdigit() or int(data["objectVersion"]) < 56
            or len(phases) != 1 or not text.startswith("// !$*UTF8*$!") or "\r" in text
            or objects[root_id].get("projectDirPath") or objects[root_id].get("projectRoot")
            or any(o.get("isa") == "XCLocalSwiftPackageReference" and o.get("relativePath") == common.KITS_DIR
                   for o in objects.values())):
        return None
    phase_id = phases[0]
    reference = _object_id(text, target_id, "reference")
    ids, sections, lists = [reference], [], []
    original = text

    def add_list(value, object_id, key, entry, before):
        if f"{key} = (" not in value[slice(*(_object_body(value, object_id) or (0, 0)))]:
            lists.append([object_id, key])
        return _add_to_list(value, object_id, key, entry, before)

    def add_section(value, section, lines):
        if f"/* End {section} section */" not in value:
            sections.append(section)
        return _add_objects(value, section, lines)

    text = add_list(text, root_id, "packageReferences",
                    f'{reference} /* XCLocalSwiftPackageReference "{common.KITS_DIR}" */',
                    "preferredProjectObjectVersion|productRefGroup|projectDirPath")
    for kit in kits:
        product = PRODUCTS[kit]
        dependency = _object_id(original, target_id, kit, "product")
        build_file = _object_id(original, target_id, kit, "build")
        ids += [dependency, build_file]
        if text is None:
            return None
        text = add_list(text, target_id, "packageProductDependencies", f"{dependency} /* {product} */",
                        "productName|productReference|productType")
        if text is None:
            return None
        text = _add_to_list(text, phase_id, "files", f"{build_file} /* {product} in Frameworks */",
                            "runOnlyForDeploymentPostprocessing")
        if text is None:
            return None
        text = add_section(text, "PBXBuildFile",
                           f"\t\t{build_file} /* {product} in Frameworks */ = {{isa = PBXBuildFile; "
                           f"productRef = {dependency} /* {product} */; }};\n")
        if text is None:
            return None
        text = add_section(text, "XCSwiftPackageProductDependency",
                           f"\t\t{dependency} /* {product} */ = {{\n"
                           f"\t\t\tisa = XCSwiftPackageProductDependency;\n"
                           f"\t\t\tpackage = {reference} /* XCLocalSwiftPackageReference \"{common.KITS_DIR}\" */;\n"
                           f"\t\t\tproductName = {product};\n\t\t}};\n")
    if text is None:
        return None
    text = add_section(text, "XCLocalSwiftPackageReference",
                       f"\t\t{reference} /* XCLocalSwiftPackageReference \"{common.KITS_DIR}\" */ = {{\n"
                       f"\t\t\tisa = XCLocalSwiftPackageReference;\n"
                       f"\t\t\trelativePath = {common.KITS_DIR};\n\t\t}};\n")
    return None if text is None else (text, ids, sections, lists)


def strip_project(text, meta):
    """Remove only the objects added by `edit_project`, even after Xcode rewrote the file."""
    ids = [i for i in meta.get("ids", []) if _ID.fullmatch(i)]
    if not ids or not any(i in text for i in ids):
        return None
    out, closing = [], None
    for line in text.splitlines(keepends=True):
        if closing is not None:
            if line.rstrip("\r\n") == closing:
                closing = None
            continue
        bare = line.strip()
        if any(bare.startswith(i) for i in ids):
            if bare.endswith("{"):
                closing = line[:len(line) - len(line.lstrip())] + "};"
            continue
        if any(re.match(r"package = " + i + r"\b", bare) for i in ids):
            continue
        out.append(line)
    if closing is not None:
        return None
    text = "".join(out)
    for object_id, key in meta.get("lists", []):
        span = _object_body(text, object_id) if _ID.fullmatch(object_id) else None
        if span and key.isalpha():
            body = text[span[0]:span[1]].replace(f"\t\t\t{key} = (\n\t\t\t);\n", "")
            text = text[:span[0]] + body + text[span[1]:]
    for section in meta.get("sections", []):
        text = text.replace(f"\n/* Begin {section} section */\n/* End {section} section */\n", "")
    return text


def _manual(kits, other_sdk, project_rel):
    code = "\n".join(_start_lines(kits, other_sdk))
    products = ", ".join(PRODUCTS[k] for k in kits)
    return [f"Open {project_rel} in Xcode, choose File > Add Package Dependencies > Add Local, "
            f"and select the {common.KITS_DIR} folder beside it.",
            f"Add the product(s) {products} to the app target (General > Frameworks, Libraries).",
            "Import them in the app entry file (RuntimeKit inside #if DEBUG), then call at the start of "
            f"App.init() or application(_:didFinishLaunchingWithOptions:):\n{code}"]


def plan(root, kits, target=None):
    found = app_targets(root, target)
    if not found:
        choices = ", ".join(_label(root, t) for t in app_targets(root)) if target else ""
        if target:
            raise Fault("TARGET_NOT_FOUND", f"No app target named {target}. Choices: {choices or 'none'}", 2)
        raise Fault("UNSUPPORTED_PROJECT", "No iOS application target found in an .xcodeproj. For a Swift "
                    "package or generated project, add the kits by hand (docs/integrate.md).", 3)
    if len(found) > 1:
        raise Fault("AMBIGUOUS_TARGET", "Several app targets; pass --target with one of: "
                    + ", ".join(_label(root, t) for t in found)[:1500], 2)
    project, data, target_id = found[0]
    objects = data["objects"]
    name = objects[target_id]["name"]
    result = common.Plan("ios", _label(root, found[0]), kits)
    base = project.parent.relative_to(root)
    pbxproj = common.relative(root, project / "project.pbxproj")
    text = common.read_text(root, pbxproj)

    manifests = [text]
    for extra in list(project.parent.glob("Podfile")) + list(project.glob("**/Package.resolved")):
        manifests.append(common.read_text(root, common.relative(root, extra)))
    other = common.crash_sdk(manifests) if "diag" in kits else ""
    if other:
        result.notes.append(f"Another crash SDK was detected ({other}); DiagKit will record logs only.")

    own = _settings(objects, objects[target_id].get("buildConfigurationList"))
    shared = _settings(objects, objects[data["rootObject"]].get("buildConfigurationList"))
    for config in sorted(set(own) | set(shared)):
        merged = dict(shared.get(config, ({}, False))[0])
        merged.update(own.get(config, ({}, False))[0])
        version = str(merged.get("IPHONEOS_DEPLOYMENT_TARGET", ""))
        if re.fullmatch(r"\d+(\.\d+)*", version) and int(version.split(".")[0]) < 16:
            raise Fault("UNSUPPORTED_PROJECT", f"The kits need iOS 16; {name} ({config}) targets {version}.", 3)
        conditions = merged.get("SWIFT_ACTIVE_COMPILATION_CONDITIONS", "")
        conditions = " ".join(conditions) if isinstance(conditions, list) else str(conditions)
        flags = str(merged.get("OTHER_SWIFT_FLAGS", ""))
        has_debug = bool(re.search(r"\bDEBUG\b", conditions) or "-DDEBUG" in flags.replace("-D ", "-D"))
        if "runtime" in kits and "debug" not in config.lower() and has_debug:
            raise Fault("RELEASE_UNSAFE", f"Configuration {config} defines DEBUG, so RuntimeKit would ship in "
                        "it. Remove DEBUG there or use --kit diag.", 3)
        if "runtime" in kits and config == "Debug" and not has_debug:
            result.notes.append("The Debug configuration does not set DEBUG in Swift Active Compilation "
                                "Conditions; RuntimeKit will not start until it does.")
    if any(c[1] for c in list(own.values()) + list(shared.values())):
        result.notes.append("Build settings from .xcconfig files were not inspected.")

    package = base / common.KITS_DIR
    for path, content in kit_files(kits).items():
        result.creates[(package / path).as_posix()] = content

    sources = _sources(root, project, data, target_id)
    if any("import DiagKit" in common.read_text(root, s) for s in sources):
        raise Fault("ALREADY_INTEGRATED", "The app already imports DiagKit without a TouchRig receipt.", 3)
    entry = _entry(root, sources)
    source = common.read_text(root, entry) if entry else None
    changed = edit_entry(source, kits, bool(other)) if entry else None
    edited = edit_project(text, data, target_id, kits)
    if changed is None or edited is None:
        reason = ("No single SwiftUI App or AppDelegate entry point with a familiar shape was found."
                  if changed is None else "project.pbxproj has a shape that is not safe to edit.")
        result.manual = [reason + " Only the kit sources will be copied; finish these steps by hand:"]
        result.manual += _manual(kits, bool(other), project.relative_to(root).as_posix())
        return result
    result.edits[entry] = (source.encode(), changed.encode())
    result.edits[pbxproj] = (text.encode(), edited[0].encode())
    result.meta = {"project": project.relative_to(root).as_posix(), "name": name, "pbxproj": pbxproj,
                   "ids": edited[1], "sections": edited[2], "lists": edited[3]}
    return result


def resolved_files(root):
    """Where Xcode may write Package.resolved while validating or building."""
    paths = [p / "project.xcworkspace" for p in projects(root)] + workspaces(root)
    return sorted({(p / "xcshareddata/swiftpm/Package.resolved").relative_to(root).as_posix() for p in paths})


def validate(root, result):
    """Prove Xcode can still read the edited project. Called after writing; failure rolls back."""
    if "project" not in result.meta:
        return
    checks = (["/usr/bin/plutil", "-lint", str(root / result.meta["pbxproj"])],
              ["/usr/bin/xcodebuild", "-list", "-project", str(root / result.meta["project"])])
    for command in checks:
        try:
            done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  cwd=root, timeout=600)
        except (OSError, subprocess.TimeoutExpired):
            raise Fault("VALIDATION_FAILED", f"Could not run {Path(command[0]).name}; nothing was changed.", 4)
        if done.returncode or (command[1] == "-list" and result.meta["name"] not in done.stdout):
            raise Fault("VALIDATION_FAILED", f"{Path(command[0]).name} rejected the edited project (or package "
                        "resolution failed); nothing was changed.", 4)
