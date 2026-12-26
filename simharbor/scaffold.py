"""Create a standalone SwiftUI project with both build profiles and independent acceptance fixtures."""

import json
import plistlib
import re
import shutil
from pathlib import Path

from .common import mkdir
from .errors import Failure, require
from .host import EXAMPLE, ROOT
from .workspace import configure


def new(destination, name=None, bundle=None):
    root = Path(destination).expanduser().absolute()
    if root.exists() or root.is_symlink():
        raise Failure("ALREADY_EXISTS", "Choose a new directory. Existing projects are never overwritten.")
    app = name or root.name
    require(re.fullmatch("[a-zA-Z][A-Za-z0-9]{0,39}", app), "app name")
    bundle = bundle or "dev.example." + app
    require(len(bundle) < 220 and re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)+", bundle), "bundle ID")
    template = ROOT / "templates/Counter"
    mkdir(root.parent)
    root.mkdir(mode=0o700)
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
    settings = root / "simharbor.json"
    manifest = json.loads(settings.read_text())
    manifest["touchrig"] = ["runtime"]
    settings.write_text(json.dumps(manifest, indent=2) + "\n")
    plist = plistlib.loads((EXAMPLE / "Info.plist").read_bytes())
    plist.pop("CFBundleURLTypes", None)
    plist.update(CFBundleName=app, CFBundleDisplayName=app)
    (root / "Info.plist").write_bytes(plistlib.dumps(plist))
    module = (EXAMPLE / "MODULE.bazel").read_text()
    (root / "MODULE.bazel").write_text(module.replace('"beacon"', '"workspace_' + app.lower() + '"'))
    for file in (".bazelversion", "MODULE.bazel.lock"):
        shutil.copyfile(EXAMPLE / file, root / file)
    for file in ("RuntimeKit.swift", "RuntimeBridge.swift", "AppLoopGATT.swift", "LICENSE"):
        shutil.copyfile(EXAMPLE / "TouchRig" / file, mkdir(root / "TouchRig") / file)
    (mkdir(root / "Sources") / "App.swift").write_text(
        (template / "App.swift").read_text().replace("__APP__", app)
    )
    shutil.copyfile(template / "UITests.swift", mkdir(root / "Tests") / (app + "UITests.swift"))
    for file in ("smoke.json", "feature.json"):
        shutil.copyfile(template / file, mkdir(root / "Tasks") / file)
    (root / ".gitignore").write_text(".DS_Store\nxcuserdata/\nDerivedData/\nbazel-*\n")
    configure(root)
    return {
        "project": str(root),
        "scheme": app,
        "bundleId": bundle,
        "profiles": ["xcode", "bazel"],
        "tasks": ["Tasks/smoke.json", "Tasks/feature.json"],
    }
