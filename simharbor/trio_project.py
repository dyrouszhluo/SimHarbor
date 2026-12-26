"""Create three native wrappers around one local web application and keep their inputs identical."""

import base64
import hashlib
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

from . import harmony, scaffold
from .common import atomic, encode, locked, mkdir, new_directory, parse_json, write_json
from .errors import Failure, require
from .host import ROOT
from .workspace import check_project_location

BASE = ROOT / "templates/Trio"
TARGETS = {
    "ios": Path("ios/Resources/index.html"),
    "android": Path("android/app/src/main/assets/web/index.html"),
    "harmony": Path("harmony") / harmony.WEB / "index.html",
}
ARCHIVE_ENTRIES = {
    "ios": "index.html",
    "android": "assets/web/index.html",
    "harmony": "resources/rawfile/web/index.html",
}
VERSION = 1
MAX_SIZE = 8 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def local_file(root, relative):
    """Generated files have fixed names. Never redirect a sync through a project symlink."""
    current = root
    for segment in Path(relative).parts:
        current = current / segment
        if current.is_symlink():
            raise Failure(
                "UNSAFE_PATH", "Use ordinary directories and files in the shared project.", path=str(relative)
            )
    return current


def read(root, relative, limit=MAX_SIZE):
    file = local_file(root, relative)
    require(file.is_file() and file.stat().st_size <= limit, f"{relative} (missing or too large)")
    with file.open("rb") as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, f"size of {relative}")
    return data


def pack(root):
    page = read(root, "shared/index.html").decode("utf-8")
    css = read(root, "shared/style.css").decode("utf-8")
    script = read(root, "shared/app.js").decode("utf-8")
    font = read(root, "shared/Manrope.woff2")
    require(font[:4] == b"wOF2", "Manrope font")
    require("</script" not in script.lower() and "</style" not in css.lower(), "inline asset closing tag")
    styles = '<link rel="stylesheet" href="style.css">'
    code = '<script src="app.js"></script>'
    if page.count(styles) != 1 or page.count(code) != 1:
        raise Failure("ASSET_LAYOUT", "Keep one style.css link and one app.js script in shared/index.html.")
    css = css.replace("url(Manrope.woff2)", "url(data:font/woff2;base64," + base64.b64encode(font).decode() + ")")
    result = page.replace(styles, "<style>" + css + "</style>").replace(code, "<script>" + script + "</script>")
    data = result.encode()
    require(len(data) <= MAX_SIZE, "combined web application (8 MiB max)")
    return data


def validate(name, bundle, template):
    require(isinstance(name, str) and re.fullmatch("[A-Za-z][A-Za-z0-9]{0,39}", name), "app name")
    harmony.check_bundle(bundle)
    require(all(re.fullmatch("[a-zA-Z][a-zA-Z0-9]*", s) for s in bundle.split(".")), "portable bundle ID")
    require(template in ("ledger", "blank"), "template")


def generate(destination, name=None, bundle=None, template="ledger"):
    root = Path(destination).expanduser().absolute()
    check_project_location(root.resolve())
    name = name if name is not None else root.name
    require(isinstance(name, str), "app name")
    bundle = "dev.example." + name.lower() if bundle is None else bundle
    validate(name, bundle, template)
    mkdir(root.parent)
    with new_directory(root) as stage:
        shared = stage / "shared"
        shutil.copytree(BASE / "shared", shared)
        page = shared / "index.html"
        page.write_text(page.read_text().replace("__APP__", name))
        (stage / "acceptance.json").write_text((BASE / f"{template}.json").read_text().replace("__APP__", name))
        for file in (BASE / template).iterdir():
            if file.is_file():
                (shared / file.name).write_text(file.read_text().replace("__APP__", name))
        blob = pack(stage)

        def replace_shell(ios):
            for source, target in (
                ("App.swift", "Sources/App.swift"),
                ("UITests.swift", f"Tests/{name}UITests.swift"),
                ("smoke.json", "Tasks/smoke.json"),
            ):
                (ios / target).write_text((BASE / "ios" / source).read_text().replace("__APP__", name))

        scaffold.new(
            stage / "ios",
            name,
            bundle,
            template="blank",
            resources=[shared / "index.html"],
            customize=replace_shell,
        )
        shutil.copytree(BASE / "android", stage / "android")
        for relative in ("app/src/main/AndroidManifest.xml", "settings.gradle", "app/build.gradle"):
            file = stage / "android" / relative
            file.write_text(file.read_text().replace("__APP__", name).replace("__BUNDLE__", bundle))
        harmony.scaffold(stage / "harmony", name, bundle)
        for path in TARGETS.values():
            mkdir((stage / path).parent)
            (stage / path).write_bytes(blob)
        meta = {"version": VERSION, "name": name, "bundle": bundle, "template": template}
        write_json(stage / "trio.json", meta)
        write_json(stage / "trio.lock.json", {"version": VERSION, "sha256": digest(blob)})
        (stage / "README.md").write_text((BASE / "README.md").read_text().replace("__APP__", name))
        (stage / ".gitignore").write_text(
            ".DS_Store\n.env\n*.p12\n*.cer\n*.p7b\n*.jks\n*.keystore\n*.key\n*.p8\nnode_modules/\n"
        )
        shutil.copyfile(ROOT / "LICENSE", stage / "LICENSE")
    return {
        **meta,
        "project": str(root),
        "sha256": digest(blob),
        "platforms": list(TARGETS),
        "preview": str(root / "shared/index.html"),
    }


@dataclass(frozen=True)
class Project:
    root: Path
    name: str
    bundle: str
    template: str

    @classmethod
    def load(cls, path):
        root = Path(path).expanduser().resolve()
        check_project_location(root)
        meta = parse_json(read(root, "trio.json", 4096))
        require(
            isinstance(meta, dict)
            and set(meta) == {"version", "name", "bundle", "template"}
            and type(meta["version"]) is int
            and meta["version"] == VERSION,
            "trio.json",
        )
        validate(meta["name"], meta["bundle"], meta["template"])
        return cls(root, meta["name"], meta["bundle"], meta["template"])

    def sync(self, *, check=False):
        with locked("trio-" + digest(str(self.root).encode())[:24]):
            data = pack(self.root)
            expected = digest(data)
            lock = parse_json(read(self.root, "trio.lock.json", 4096))
            require(
                isinstance(lock, dict)
                and type(lock.get("version")) is int
                and lock.get("version") == VERSION
                and isinstance(lock.get("sha256"), str)
                and re.fullmatch(r"[0-9a-f]{64}", lock["sha256"]),
                "trio.lock.json",
            )
            previous = lock["sha256"]
            before: Dict[str, Optional[str]] = {}
            stale = []
            conflicts = []
            for platform, relative in TARGETS.items():
                dest = local_file(self.root, relative)
                old = digest(read(self.root, relative)) if dest.exists() else None
                before[platform] = old
                if old not in (previous, expected, None):
                    conflicts.append(platform)
                if old != expected:
                    stale.append(platform)
            if conflicts and not check:
                raise Failure(
                    "GENERATED_EDIT",
                    "A generated copy was edited. Move your changes into shared/ and save or remove that copy before syncing.",
                    1,
                    platforms=conflicts,
                )
            if not check:
                for p in stale:
                    relative = TARGETS[p]
                    target = local_file(self.root, relative)
                    mkdir(target.parent)
                    require(
                        (digest(read(self.root, relative)) if target.exists() else None) == before[p],
                        "unchanged target during sync",
                    )
                    atomic(target, data, exclusive=before[p] is None)
                require(
                    pack(self.root) == data and all(read(self.root, path) == data for path in TARGETS.values()),
                    "unchanged web assets during sync",
                )
                if previous != expected:
                    atomic(
                        self.root / "trio.lock.json",
                        (encode({"version": VERSION, "sha256": expected}) + "\n").encode(),
                    )
            passed = not check or (not stale and expected == previous)
            return {
                "phase": "verified" if passed else "failed",
                "source": expected,
                "recorded": previous if check else expected,
                "platforms": before if check else dict.fromkeys(TARGETS, expected),
                "changed": [] if check else stale,
                "stale": stale if check else [],
                "conflicts": conflicts,
            }

    def require_current(self):
        result = self.sync(check=True)
        if result["phase"] != "verified":
            raise Failure("ASSETS_STALE", "Run harbor trio sync before building.", 1, details=result)
        return result["source"]
