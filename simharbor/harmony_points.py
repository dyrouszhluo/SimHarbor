"""Map a reviewed ArkTS source line to the generated location in an installed debug HAP."""

import hashlib
import io
import re
import zipfile
import zlib
from typing import NamedTuple

from .common import parse_json
from .errors import Failure

SOURCE = "entry/src/main/ets/editor/Project.ets"
CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


class Point(NamedTuple):
    url: str
    generated: int  # Ark CDP uses zero-based lines.
    original: int  # Editor and debugger evidence use one-based lines.


def _fields(segment):
    """Signed base64 VLQ deltas as defined by version 3 source maps."""
    value = shift = 0
    for char in segment:
        digit = CHARS.index(char)
        value |= (digit & 31) << shift
        if digit & 32:
            shift += 5
            if shift > 30:
                raise ValueError
        else:
            yield -(value >> 1) if value & 1 else value >> 1
            value = shift = 0
    if shift:
        raise ValueError


def _generated(mapping, line):
    # Only the generated column resets at each semicolon. The other fields
    # (including source index and original line) carry across generated lines.
    if mapping.get("version") != 3 or mapping.get("sources") != [SOURCE]:
        raise ValueError
    text = mapping["mappings"]
    if type(text) is not str or len(text) > 256 << 10:
        raise ValueError
    locations = set()
    source = original = 0
    for generated, group in enumerate(text.split(";")):
        if not group:
            continue
        for segment in group.split(","):
            if not 0 < len(segment) <= 35:
                raise ValueError
            values = list(_fields(segment))
            if len(values) == 1:
                continue
            if len(values) not in (4, 5):
                raise ValueError
            source += values[1]
            original += values[2]
            if source != 0 or original < 0:
                raise ValueError
            if original + 1 == line:
                locations.add(generated)
    if len(locations) != 1:
        raise ValueError
    return locations.pop()


def split_point(project, hap, expected):
    """No extracted paths, external maps or project-supplied commands."""
    try:
        marker = "this.clips.splice(this.selected, 1, new Clip("
        rows = (project / SOURCE).read_text(encoding="utf-8").splitlines()
        (line,) = [i for i, row in enumerate(rows, 1) if marker in row]
        if not 0 < hap.stat().st_size <= 512 << 20:
            raise ValueError
        data = hap.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            (entry,) = [e for e in archive.infolist() if e.filename == "ets/sourceMaps.map"]
            if entry.file_size > 4 << 20:
                raise ValueError
            maps = parse_json(archive.read(entry))
        (url,) = [
            k for k in maps if re.fullmatch(r"entry\|entry\|[\w.-]{1,64}\|src/main/ets/editor/Project\.ts", k)
        ]
        return Point(url, _generated(maps[url], line), line)
    except (
        ValueError,
        TypeError,
        OSError,
        AttributeError,
        KeyError,
        EOFError,
        RuntimeError,
        zipfile.BadZipFile,
        zlib.error,
        Failure,
    ):
        raise Failure(
            "NO_LINE", "Cannot uniquely map the split line in the installed HarmonyOS debug build.", 3
        ) from None
