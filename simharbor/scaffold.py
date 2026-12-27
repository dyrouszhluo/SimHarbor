"""Create a standalone SwiftUI project with both build profiles and independent acceptance fixtures."""

import json
import plistlib
import re
import shutil
from pathlib import Path

from .common import mkdir, new_directory
from .errors import Failure, require
from .host import EXAMPLE, ROOT
from .workspace import check_project_location, configure


def new(destination, name=None, bundle=None, *, template="counter", title=None, resources=(), customize=None):
    root = Path(destination).expanduser().absolute()
    if root.exists() or root.is_symlink():
        raise Failure("ALREADY_EXISTS", "Choose a new directory. Existing projects are never overwritten.")
    check_project_location(root.resolve())
    app = name or root.name
    require(re.fullmatch("[a-zA-Z][A-Za-z0-9]{0,39}", app), "app name")
    bundle = bundle or "dev.example." + app
    require(len(bundle) < 220 and re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)+", bundle), "bundle ID")
    require(template in ("counter", "blank"), "template")
    require(
        title is None or isinstance(title, str) and title.isprintable() and 1 <= len(title.strip()) <= 48,
        "display name",
    )
    assets = [Path(p).expanduser().resolve(strict=True) for p in resources]
    require(
        len(assets) <= 64 and len({p.name.casefold() for p in assets}) == len(assets), "unique resource names"
    )
    require(
        all(
            p.is_file()
            and p.suffix.lower()
            in {".mp4", ".mov", ".png", ".jpg", ".jpeg", ".wav", ".aac", ".m4a", ".json", ".html"}
            for p in assets
        ),
        "resource",
    )
    tasks = ["smoke.json"] if template == "blank" else ["smoke.json", "feature.json"]
    template = ROOT / "templates" / template.capitalize()
    mkdir(root.parent)
    with new_directory(root) as staging:
        _populate(staging, app, bundle, title, template, assets, tasks)
        if customize is not None:
            customize(staging)
            tasks = sorted(entry.name for entry in (staging / "Tasks").glob("*.json"))
        configure(staging)
    return {
        "project": str(root),
        "scheme": app,
        "bundleId": bundle,
        "profiles": ["xcode", "bazel"],
        "tasks": ["Tasks/" + task for task in tasks],
    }


def _populate(root, app, bundle, title, template, assets, tasks):
    for source in (
        "Beacon.xcodeproj/project.pbxproj",
        "Beacon.xcodeproj/xcshareddata/xcschemes/Beacon.xcscheme",
        "BUILD.bazel",
        "simharbor.json",
    ):
        target = root / source.replace("Beacon", app)
        mkdir(target.parent)
        body = (EXAMPLE / source).read_text().replace("dev.simharbor.Beacon", "__BUNDLE__")
        target.write_text(body.replace("Beacon", app).replace("__BUNDLE__", bundle))
    if assets:
        for asset in assets:
            shutil.copyfile(asset, mkdir(root / "Resources") / asset.name)
        project = root / (app + ".xcodeproj") / "project.pbxproj"
        body = project.read_text()
        for before, after in (
            (
                "children = (D00000000000000000000020,",
                "children = (D00000000000000000000020,D00000000000000000000027,",
            ),
            (
                "fileSystemSynchronizedGroups = (D00000000000000000000020);",
                "fileSystemSynchronizedGroups = (D00000000000000000000020,D00000000000000000000027);",
            ),
            (
                "buildPhases = (D00000000000000000000040);",
                "buildPhases = (D00000000000000000000040,D00000000000000000000044);",
            ),
            (
                "  D00000000000000000000023 = {isa",
                '  D00000000000000000000027 = {isa = PBXFileSystemSynchronizedRootGroup; path = Resources; sourceTree = "<group>";};\n  D00000000000000000000044 = {isa = PBXResourcesBuildPhase; buildActionMask = 2147483647; files = (); runOnlyForDeploymentPostprocessing = 0;};\n  D00000000000000000000023 = {isa',
            ),
        ):
            require(body.count(before) == 1, "Xcode resource template")
            body = body.replace(before, after)
        project.write_text(body)
        bazel = root / "BUILD.bazel"
        bazel.write_text(
            bazel.read_text().replace("    families =", '    resources = glob(["Resources/*"]),\n    families =')
        )
    settings = root / "simharbor.json"
    manifest = json.loads(settings.read_text())
    manifest["touchrig"] = ["runtime"]
    settings.write_text(json.dumps(manifest, indent=2) + "\n")
    plist = plistlib.loads((EXAMPLE / "Info.plist").read_bytes())
    plist.pop("CFBundleURLTypes", None)
    plist.update(CFBundleName=app, CFBundleDisplayName=title.strip() if title else app)
    (root / "Info.plist").write_bytes(plistlib.dumps(plist))
    module = (EXAMPLE / "MODULE.bazel").read_text()
    (root / "MODULE.bazel").write_text(module.replace('"beacon"', '"workspace_' + app.lower() + '"'))
    for file in (".bazelversion", "MODULE.bazel.lock"):
        shutil.copyfile(EXAMPLE / file, root / file)
    for file in (
        "RuntimeKit.swift",
        "RuntimeBridge.swift",
        "AppInspector.swift",
        "AnimationWatch.swift",
        "NetworkCapture.swift",
        "AppLoopGATT.swift",
        "LICENSE",
    ):
        shutil.copyfile(EXAMPLE / "TouchRig" / file, mkdir(root / "TouchRig") / file)
    (mkdir(root / "Sources") / "App.swift").write_text(
        (template / "App.swift").read_text().replace("__APP__", app)
    )
    shutil.copyfile(template / "UITests.swift", mkdir(root / "Tests") / (app + "UITests.swift"))
    for file in tasks:
        shutil.copyfile(template / file, mkdir(root / "Tasks") / file)
    (root / ".gitignore").write_text(".DS_Store\nxcuserdata/\nDerivedData/\nbazel-*\n")
