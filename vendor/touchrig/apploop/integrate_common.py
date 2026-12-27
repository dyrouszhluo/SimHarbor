"""Path safety, source masking and marked blocks shared by the integrate planners."""

import os
from pathlib import Path
import re

from .extension_api import Fault

KITS_DIR = "TouchRigKits"
SKIP_DIRS = {".git", ".build", "build", ".gradle", "Pods", "Carthage", "DerivedData", "node_modules",
             ".swiftpm", KITS_DIR, ".touchrig"}
PROVIDERS = Path(__file__).resolve().parent.parent / "providers"
CRASH_SDKS = re.compile(r"(?i)crashlytics|io\.sentry|sentry-(?:cocoa|android)|Sentry/|getsentry|"
                        r"\bbugly|bugsnag|appcenter-crashes|AppCenterCrashes|kscrash|plcrashreporter|ch\.acra")
MAX_TEXT = 2 * 1024 * 1024


class Plan:
    """Proposed changes. `edits` and `creates` are keyed by project-relative POSIX paths."""

    def __init__(self, platform, target, kits):
        self.platform, self.target, self.kits = platform, target, list(kits)
        self.edits, self.creates = {}, {}
        self.manual, self.notes = [], []
        self.meta = {}


def safe_path(root, relative):
    """Resolve a project-relative path, refusing symlinks and anything outside the project."""
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise Fault("UNSAFE_PATH", "A path leaves the project.", 2)
    current = root
    for part in path.parts:
        current = current / part
        if current.is_symlink():
            raise Fault("UNSAFE_PATH", f"Refusing a symlink: {current.relative_to(root).as_posix()}", 2)
    return current


def relative(root, path):
    try:
        value = Path(path).relative_to(root).as_posix()
    except ValueError:
        raise Fault("UNSAFE_PATH", "A path leaves the project.", 2)
    safe_path(root, value)
    return value


def read_bytes(root, rel):
    path = safe_path(root, rel)
    if not path.is_file() or path.stat().st_size > MAX_TEXT * 4:
        raise Fault("UNSUPPORTED_PROJECT", f"Cannot read a regular file: {rel}", 3)
    return path.read_bytes()


def read_text(root, rel):
    try:
        return read_bytes(root, rel).decode("utf-8")
    except UnicodeDecodeError:
        raise Fault("UNSUPPORTED_PROJECT", f"File is not UTF-8: {rel}", 3)


def walk(root, depth=12):
    """Yield (directory, subdirectory names, file names) without following links."""
    for parent, dirs, files in os.walk(root, followlinks=False):
        here = Path(parent)
        level = len(here.relative_to(root).parts)
        keep = sorted(d for d in dirs if d not in SKIP_DIRS and not (here / d).is_symlink())
        yield here, keep, sorted(f for f in files if not (here / f).is_symlink())
        dirs[:] = keep if level < depth else []


def mask(text):
    """Blank comments and string literals, keeping length, so braces and keywords can be located."""
    out, i, n = list(text), 0, len(text)

    def blank(start, end):
        for k in range(start, min(end, n)):
            if out[k] not in "\r\n":
                out[k] = " "

    while i < n:
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = n if end < 0 else end
        elif text.startswith("/*", i):
            level, end = 1, i + 2
            while end < n and level:
                if text.startswith("/*", end):
                    level, end = level + 1, end + 2
                elif text.startswith("*/", end):
                    level, end = level - 1, end + 2
                else:
                    end += 1
        elif text[i] in "#\"'":
            hashes = 0
            while i + hashes < n and text[i + hashes] == "#":
                hashes += 1
            start = i + hashes
            if start >= n or text[start] not in "\"'":
                i += max(hashes, 1)
                continue
            quote = '"""' if text.startswith('"""', start) else text[start]
            close, end = quote + "#" * hashes, start + len(quote)
            while end < n and not text.startswith(close, end):
                end += 2 if text[end] == "\\" and not hashes else 1
            end += len(close)
        else:
            i += 1
            continue
        blank(i, end)
        i = end
    return "".join(out)


def matching(masked, opening):
    """Index of the brace or parenthesis closing the one at `opening`, or -1."""
    pair = {"{": "}", "(": ")"}[masked[opening]]
    level = 0
    for index in range(opening, len(masked)):
        if masked[index] == masked[opening]:
            level += 1
        elif masked[index] == pair:
            level -= 1
            if not level:
                return index
    return -1


def depth_at(masked, start, index):
    return masked.count("{", start, index) - masked.count("}", start, index)


def newline(text):
    return "\r\n" if "\r\n" in text else "\n"


def block(name, lines, indent="", comment="//", nl="\n", was=()):
    """A marked block. `was` keeps replaced lines so reversal can put them back."""
    body = [f"{comment} touchrig:begin {name}"]
    body += [f"{comment} touchrig:was {line}" for line in was]
    body += list(lines) + [f"{comment} touchrig:end {name}"]
    return "".join((indent + line if line else "") + nl for line in body)


def insert_after_line(text, index, addition):
    """Insert whole lines after the line containing `index`."""
    end = text.find("\n", index)
    if end < 0:
        return text + newline(text) + addition
    return text[:end + 1] + addition + text[end + 1:]


def insert_in_braces(text, opening, addition):
    """Insert whole lines directly after the `{` at `opening`."""
    end = text.find("\n", opening)
    if end >= 0 and not text[opening + 1:end].strip():
        return text[:end + 1] + addition + text[end + 1:]
    return text[:opening + 1] + newline(text) + addition + text[opening + 1:]


def append(text, addition):
    nl = newline(text)
    if text and not text.endswith("\n"):
        text += nl
    return text + addition


_BEGIN = re.compile(r"^\s*(?://|#|<!--)\s*touchrig:begin ([A-Za-z0-9_.-]+)")


def strip_blocks(text):
    """Reverse marked blocks only. Returns (text, count), or (None, 0) when markers are unbalanced."""
    out, name, count = [], None, 0
    for line in text.splitlines(keepends=True):
        if name is None:
            found = _BEGIN.match(line)
            if found:
                name, count = found.group(1), count + 1
            else:
                out.append(line)
            continue
        if re.match(r"^\s*(?://|#|<!--)\s*touchrig:end " + re.escape(name) + r"(?:\s|$)", line):
            name = None
            continue
        was = re.match(r"^\s*(?://|#) touchrig:was (.*?)(\r?\n)?$", line)
        if was:
            out.append(was.group(1) + (was.group(2) or ""))
    return (None, 0) if name is not None else ("".join(out), count)


def crash_sdk(texts):
    found = sorted({match.group(0).strip("/").lower() for text in texts for match in CRASH_SDKS.finditer(text)})
    return ", ".join(found[:5])
