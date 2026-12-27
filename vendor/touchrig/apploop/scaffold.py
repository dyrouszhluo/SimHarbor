"""`apploop new`: copy a starter app template into a new directory."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import tempfile
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{0,39}")
SEGMENT = {"ios": re.compile(r"[A-Za-z][A-Za-z0-9-]*"), "android": re.compile(r"[a-z][a-z0-9_]*")}
# Java and Kotlin words that cannot appear in an Android package name.
RESERVED = frozenset(
    "abstract as assert boolean break byte case catch char class const continue default do double else enum "
    "extends false final finally float for fun goto if implements import in instanceof int interface is long "
    "native new null object package private protected public return short static strictfp super switch "
    "synchronized this throw throws transient true try typealias typeof val var void volatile when while".split())
# Names that would shadow a framework or template type.
TAKEN = frozenset({"SwiftUI", "Swift", "Foundation", "App", "Scene", "View", "Text", "Button", "ContentView",
                   "MainActivity", "R", "Test"})


def add_parser(subparsers):
    parser = subparsers.add_parser("new", help="Create a starter iOS or Android app", allow_abbrev=False)
    parser.add_argument("--platform", choices=("ios", "android"), required=True)
    parser.add_argument("--name", required=True, help="App name: letters and digits, starting with a letter")
    parser.add_argument("--id", dest="app_id", required=True, help="Bundle or application id, such as com.example.demo")
    parser.add_argument("--output", required=True, help="New project directory. It must not exist.")


def _fail(code, message, exit_code=2):
    return {"ok": False, "exitCode": exit_code, "error": {"code": code, "message": message}}


def _valid_id(platform, value):
    parts = value.split(".")
    return (len(value) <= 155 and len(parts) >= 2
            and all(SEGMENT[platform].fullmatch(part) for part in parts)
            and not (platform == "android" and RESERVED.intersection(parts)))


def create(platform, name, app_id, output, base):
    if not NAME.fullmatch(name) or name in TAKEN:
        return _fail("INVALID_NAME", "Use 1-40 letters and digits, starting with a letter, "
                     "and avoid framework type names.")
    if not _valid_id(platform, app_id):
        return _fail("INVALID_ID", "Use a reverse-domain id such as com.example.demo. Android allows lowercase "
                     "letters, digits and underscores without Java or Kotlin keywords.")
    source = TEMPLATES / f"{platform}-app"
    if not source.is_dir():
        return _fail("TEMPLATE_UNAVAILABLE", "This installation does not include app templates.", 3)
    target = Path(os.path.abspath(Path(base) / Path(output).expanduser()))
    if os.path.lexists(target):
        return _fail("OUTPUT_EXISTS", f"Refusing to write into an existing path: {target}")
    if not target.parent.is_dir():
        return _fail("OUTPUT_PARENT_MISSING", f"Create the parent directory first: {target.parent}")

    def fill(text):
        return text.replace("__NAME__", name).replace("__BUNDLE_ID__", app_id)

    staging = None
    try:
        staging = Path(tempfile.mkdtemp(prefix=".apploop-new-", dir=str(target.parent)))
        files = []
        for path in sorted(source.rglob("*")):
            relative = path.relative_to(source)
            if path.is_symlink() or not path.is_file() or path.name == ".DS_Store" or {
                    "build", ".gradle", ".kotlin", "xcuserdata"}.intersection(relative.parts):
                continue
            written = Path(fill(relative.as_posix()))
            (staging / written).parent.mkdir(parents=True, exist_ok=True)
            (staging / written).write_bytes(fill(path.read_text(encoding="utf-8")).encode("utf-8"))
            files.append(written.as_posix())
        # mkdtemp is private; give the project the usual directory permissions.
        mask = os.umask(0)
        os.umask(mask)
        os.chmod(staging, 0o777 & ~mask)
        if os.path.lexists(target):
            return _fail("OUTPUT_EXISTS", f"Refusing to write into an existing path: {target}")
        os.rename(staging, target)
        staging = None
    except OSError as error:
        return _fail("CREATE_FAILED", f"Could not create the project: {error.strerror or error}", 4)
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
    launcher = shlex.quote(str(TEMPLATES.parent / "bin" / "apploop"))
    return {"ok": True, "exitCode": 0, "platform": platform, "project": str(target), "files": files,
            "next": [f"{launcher} --project {shlex.quote(str(target))} integrate plan"]}


def run(args, project):
    return create(args.platform, args.name, args.app_id, args.output, project)
