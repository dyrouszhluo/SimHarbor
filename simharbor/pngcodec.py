"""Strict, bounded PNG reader and writer using only the standard library.

Supports non-interlaced 8-bit RGB and RGBA images.  Transparency is composited
on white and colour-management chunks are ignored.  Malformed or unsupported
input raises ValueError; I/O problems raise OSError.
"""

import errno
import os
import re
import secrets
import stat
import struct
import sys
import zlib
from array import array
from functools import lru_cache
from itertools import accumulate
from operator import getitem
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

__all__ = ["decode_png", "encode_png", "read_png", "write_png"]

MAX_SIDE = 16384
MAX_PIXELS = 4096 * 4096
# Enough for an incompressible 4096x4096 RGBA image plus container overhead.
MAX_FILE_BYTES = 72 * 1024 * 1024
MAX_CHUNKS = 65536

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CHUNK_TYPE = re.compile(rb"[A-Za-z]{2}[A-Z][A-Za-z]")
_IDLE_RUN = re.compile(rb"\0{16,}")
# Non-opaque alpha values, joined across short opaque gaps.
_TRANSLUCENT = re.compile(rb"[^\xff]+(?:\xff{1,31}[^\xff]+)*")
_INPUT_STEP = 64 * 1024  # bounds the cost of copying zlib's unconsumed_tail
_OUTPUT_STEP = 1024 * 1024
_LOW_BYTE = 0 if sys.byteorder == "little" else array("I").itemsize - 1


def read_png(path: Path) -> Tuple[int, int, bytes]:
    """Return (width, height, tightly packed RGB bytes) for a PNG file."""
    return decode_png(_read_file(_path_text(path)))


def decode_png(data: bytes) -> Tuple[int, int, bytes]:
    """Decode an in-memory PNG with the same limits as a file."""
    if not isinstance(data, bytes) or len(data) > MAX_FILE_BYTES:
        raise ValueError("invalid PNG buffer")
    try:
        width, height, bpp, key, idat = _parse(data)
        return width, height, _decode(width, height, bpp, key, idat)
    except zlib.error as exc:
        raise ValueError(f"invalid PNG compressed data: {exc}") from exc
    except MemoryError as exc:
        raise OSError(errno.ENOMEM, "not enough memory to decode PNG") from exc


def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    """Encode tightly packed RGB bytes as a lossless 8-bit RGB PNG."""
    for value in (width, height):
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError("PNG dimensions must be integers")
    _check_size(width, height)
    if not isinstance(rgb, (bytes, bytearray)):
        raise ValueError("rgb must be bytes")
    stride = width * 3
    if len(rgb) != stride * height:
        raise ValueError(f"rgb must hold {stride * height} bytes, got {len(rgb)}")
    try:
        packer = zlib.compressobj(6)
        parts = []
        with memoryview(rgb) as view:
            for start in range(0, len(rgb), stride):
                parts.append(packer.compress(b"\0"))
                parts.append(packer.compress(view[start : start + stride]))
        parts.append(packer.flush())
        header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        content = b"".join(
            (
                _SIGNATURE,
                _chunk(b"IHDR", header),
                _chunk(b"IDAT", b"".join(parts)),
                _chunk(b"IEND", b""),
            )
        )
    except zlib.error as exc:
        raise ValueError(f"cannot compress PNG: {exc}") from exc
    except MemoryError as exc:
        raise OSError(errno.ENOMEM, "not enough memory to encode PNG") from exc
    return content


def write_png(path: Path, width: int, height: int, rgb: bytes) -> None:
    """Atomically write tightly packed RGB bytes as an 8-bit RGB PNG."""
    target = _path_text(path)
    content = encode_png(width, height, rgb)

    # os.open rather than mkstemp so the result gets normal umask permissions.
    temporary = os.path.join(os.path.dirname(target), f".pngcodec-{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    descriptor = os.open(temporary, flags, 0o666)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _path_text(path: Path) -> str:
    try:
        return os.fsdecode(path)
    except TypeError as exc:
        raise ValueError("path must be a filesystem path") from exc


def _check_size(width: int, height: int) -> None:
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
        raise ValueError(f"PNG sides must be 1..{MAX_SIDE} pixels")
    if width * height > MAX_PIXELS:
        raise ValueError(f"PNG exceeds {MAX_PIXELS} pixels")


def _chunk(kind: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(payload, zlib.crc32(kind))
    return b"".join((struct.pack(">I", len(payload)), kind, payload, struct.pack(">I", crc)))


def _read_file(path: str) -> bytes:
    # O_NONBLOCK keeps open() from hanging on a FIFO before it can be rejected.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("PNG path is not a regular file")
        if info.st_size > MAX_FILE_BYTES:
            raise ValueError(f"PNG file exceeds {MAX_FILE_BYTES} bytes")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            data = stream.read(info.st_size + 1)
    finally:
        os.close(descriptor)
    if len(data) != info.st_size:
        raise ValueError("PNG file changed while being read")
    return data


def _parse(data: bytes) -> Tuple[int, int, int, Optional[bytes], List[memoryview]]:
    """Validate the container; return size, bytes per pixel, colour key, IDATs."""
    if not data.startswith(_SIGNATURE):
        raise ValueError("not a PNG file")
    view = memoryview(data)
    position = len(_SIGNATURE)
    width = height = bpp = 0
    key = None
    idat = []  # type: List[memoryview]
    seen = set()
    previous = b""

    for _ in range(MAX_CHUNKS):
        if len(data) - position < 12:
            raise ValueError("truncated PNG")
        length = int.from_bytes(view[position : position + 4], "big")
        if length > len(data) - position - 12:
            raise ValueError("PNG chunk extends past end of file")
        kind = bytes(view[position + 4 : position + 8])
        if not _CHUNK_TYPE.fullmatch(kind):
            raise ValueError(f"invalid PNG chunk type {kind!r}")
        end = position + 8 + length
        if zlib.crc32(view[position + 4 : end]) != int.from_bytes(view[end : end + 4], "big"):
            raise ValueError(f"bad CRC in PNG chunk {kind!r}")
        payload = view[position + 8 : end]
        position = end + 4

        if (kind == b"IHDR") == bool(seen):
            raise ValueError("PNG must have exactly one IHDR, as its first chunk")
        if kind in (b"PLTE", b"tRNS") and (kind in seen or idat):
            raise ValueError(f"duplicate or misplaced PNG chunk {kind!r}")

        if kind == b"IHDR":
            if length != 13:
                raise ValueError("invalid IHDR length")
            width, height, depth, colour, compression, filtering, interlace = struct.unpack(">IIBBBBB", payload)
            _check_size(width, height)
            if depth != 8 or colour not in (2, 6):
                raise ValueError("only 8-bit RGB and RGBA PNGs are supported")
            if compression or filtering:
                raise ValueError("invalid PNG compression or filter method")
            if interlace:
                raise ValueError("interlaced PNGs are not supported")
            bpp = 3 if colour == 2 else 4
        elif kind == b"IDAT":
            if idat and previous != b"IDAT":
                raise ValueError("PNG IDAT chunks are not consecutive")
            idat.append(payload)
        elif kind == b"IEND":
            if length:
                raise ValueError("PNG IEND chunk is not empty")
            if position != len(data):
                raise ValueError("trailing data after PNG IEND")
            if not idat:
                raise ValueError("PNG has no IDAT chunk")
            return width, height, bpp, key, idat
        elif kind == b"PLTE":
            if length % 3 or not 3 <= length <= 768 or b"tRNS" in seen:
                raise ValueError("invalid PNG PLTE chunk")
        elif kind == b"tRNS":
            # 16-bit samples; at 8-bit depth the high bytes must be zero.
            if bpp != 3 or length != 6 or any(payload[::2]):
                raise ValueError("invalid PNG tRNS chunk")
            key = bytes(payload[1::2])
        elif not kind[0] & 0x20:
            raise ValueError(f"unknown critical PNG chunk {kind!r}")
        seen.add(kind)
        previous = kind
    raise ValueError(f"PNG has more than {MAX_CHUNKS} chunks")


def _scanlines(idat: List[memoryview], size: int, count: int) -> Iterator[bytes]:
    """Inflate exactly count scanlines of size bytes, in bounded steps."""
    inflater = zlib.decompressobj()
    remaining = size * count
    pending = b""
    pieces = (
        payload[start : start + _INPUT_STEP] for payload in idat for start in range(0, len(payload), _INPUT_STEP)
    )
    finished = False
    while not finished:
        # A final empty piece drains output zlib still holds after its last input.
        piece = next(pieces, None)
        finished = piece is None
        source = b"" if piece is None else piece
        while True:
            if inflater.eof:
                if source:
                    raise ValueError("trailing data after PNG image stream")
                break
            output = inflater.decompress(source, min(_OUTPUT_STEP, remaining + 1))
            if len(output) > remaining:
                raise ValueError("PNG has more image data than expected")
            if inflater.unused_data:
                raise ValueError("trailing data after PNG image stream")
            remaining -= len(output)
            pending += output
            whole = len(pending) - len(pending) % size
            for start in range(0, whole, size):
                yield pending[start : start + size]
            pending = pending[whole:]
            source = inflater.unconsumed_tail
            if not source and not (finished and output):
                break
    if remaining or not inflater.eof:
        raise ValueError("PNG image data is truncated")


def _decode(width: int, height: int, bpp: int, key: Optional[bytes], idat: List[memoryview]) -> bytes:
    stride = width * bpp
    zero = bytes(stride)
    low = int.from_bytes(b"\x7f" * stride, "little")
    high = int.from_bytes(b"\x80" * stride, "little")
    key_tables = None
    if key is not None:
        key_tables = [bytes(255 * (value == k) for value in range(256)) for k in key]

    rows = []
    row = zero
    rgb = b""
    for line in _scanlines(idat, stride + 1, height):
        method, line = line[0], line[1:]
        prior = row
        if method == 0:
            row = line
        elif method == 2:
            if line != zero:
                # Add all bytes modulo 256 at once inside two big integers.
                x = int.from_bytes(line, "little")
                y = int.from_bytes(prior, "little")
                row = (((x & low) + (y & low)) ^ ((x ^ y) & high)).to_bytes(stride, "little")
        elif method <= 4:
            planes = bytearray(stride)
            unfilter = _UNFILTER[method]
            for channel in range(bpp):
                planes[channel::bpp] = unfilter(line[channel::bpp], prior[channel::bpp])
            row = bytes(planes)
        else:
            raise ValueError(f"invalid PNG filter type {method}")

        if row is not prior or not rows:
            if bpp == 4:
                rgb = _composite(row, width)
            elif key_tables is not None:
                rgb = _apply_key(row, width, key_tables)
            else:
                rgb = row
        rows.append(rgb)
    return b"".join(rows)


# Each unfilter function handles one colour channel of one row.


def _running_sum(line: bytes, start: int) -> bytes:
    """Undo a left-neighbour predictor, with start as the initial value."""
    if line.count(0, 1) == len(line) - 1:
        return bytes(((line[0] + start) & 255,)) * len(line)
    sums = array("I", accumulate(line, initial=start)).tobytes()
    size = len(sums) // (len(line) + 1)
    return sums[size + _LOW_BYTE :: size]


def _sub(line: bytes, above: bytes) -> bytes:
    return _running_sum(line, 0)


def _average(line: bytes, above: bytes) -> bytes:
    if bytes(16) not in line:
        return _average_loop(line, above, 0)
    # Zero bytes in idle mark residual 0 under an unchanged "above". Over such a
    # run "left" halves its distance to "above" each step, so it is constant
    # after eight steps and the rest is filled without looping.
    width = len(line)
    idle = int.from_bytes(above, "little") ^ int.from_bytes(b"\0" + above[:-1], "little")
    idle = (idle | int.from_bytes(line, "little")).to_bytes(width, "little")
    result = bytearray()
    start = left = 0
    for run in _IDLE_RUN.finditer(idle):
        begin, end = run.span()
        begin += 8
        result += _average_loop(line[start:begin], above[start:begin], left)
        left = result[-1]
        result += bytes((left,)) * (end - begin)
        start = end
    if start < width:
        result += _average_loop(line[start:], above[start:], left)
    return bytes(result)


def _average_loop(line: bytes, above: bytes, a: int) -> bytes:
    """Undo Average given the pixel to the left (a)."""
    return bytes([a := (x + ((a + b) >> 1)) & 255 for x, b in zip(line, above)])


def _paeth(line: bytes, above: bytes) -> bytes:
    # Over a constant row the predictor is "above" once, then always "left".
    if above.count(above[0]) == len(above):
        return _running_sum(line, above[0])
    # Zero bytes in idle mark residual 0 under above == corner: "left" repeats.
    # Long runs of them, typical of flat UI areas, are filled without looping.
    width = len(line)
    corner = b"\0" + above[:-1]
    idle = int.from_bytes(above, "little") ^ int.from_bytes(corner, "little")
    idle = (idle | int.from_bytes(line, "little")).to_bytes(width, "little")
    result = bytearray()
    start = left = 0
    for run in _IDLE_RUN.finditer(idle):
        begin, end = run.span()
        if begin > start:
            result += _paeth_loop(line[start:begin], above[start:begin], left, corner[start])
            left = result[-1]
        result += bytes((left,)) * (end - begin)
        start = end
    if start < width:
        result += _paeth_loop(line[start:], above[start:], left, corner[start])
    return bytes(result)


def _paeth_loop(line: bytes, above: bytes, a: int, c: int) -> bytes:
    """Undo Paeth given the pixels to the left (a) and above-left (c)."""
    result = []
    append = result.append
    for x, b in zip(line, above):
        # Equivalent to the specification: outside [a, b] the prediction is the
        # opposite extreme; inside it is whichever of a, b, c is nearest a+b-c.
        if a < b:
            if c >= b:
                pass
            elif c <= a:
                a = b
            else:
                pa = b - c
                pb = c - a
                if pa + pa > pb:
                    a = b if pb + pb <= pa else c
        elif c >= a:
            a = b
        elif c > b:
            pa = c - b
            pb = a - c
            if pa + pa > pb:
                a = b if pb + pb <= pa else c
        a = (a + x) & 255
        append(a)
        c = b
    return bytes(result)


_UNFILTER = {1: _sub, 3: _average, 4: _paeth}


@lru_cache(maxsize=None)
def _blend_tables() -> List[bytes]:
    """tables[alpha][value] is value composited on white, rounded to nearest."""
    return [bytes((v * a + 255 * (255 - a) + 127) // 255 for v in range(256)) for a in range(256)]


def _composite(row: bytes, width: int) -> bytes:
    alpha = row[3::4]
    first = alpha[0]
    uniform = alpha.count(first) == width
    if uniform and first == 0:
        return b"\xff" * (width * 3)
    rgb = bytearray(width * 3)
    if uniform and first == 255:
        for channel in range(3):
            rgb[channel::3] = row[channel::4]
    elif uniform:
        table = _blend_tables()[first]
        for channel in range(3):
            rgb[channel::3] = row[channel::4].translate(table)
    elif alpha.count(255) * 20 >= width * 19:
        # Nearly opaque: copy the row, then blend only the translucent spans.
        blend = _blend_tables()
        for channel in range(3):
            rgb[channel::3] = row[channel::4]
        for span in _TRANSLUCENT.finditer(alpha):
            start, end = span.span()
            tables = list(map(blend.__getitem__, alpha[start:end]))
            for channel in range(3):
                rgb[3 * start + channel : 3 * end : 3] = bytes(
                    map(getitem, tables, row[4 * start + channel : 4 * end : 4])
                )
    else:
        tables = list(map(_blend_tables().__getitem__, alpha))
        for channel in range(3):
            rgb[channel::3] = bytes(map(getitem, tables, row[channel::4]))
    return bytes(rgb)


def _apply_key(row: bytes, width: int, tables: List[bytes]) -> bytes:
    """Turn pixels equal to the tRNS colour key white."""
    planes = [row[channel::3] for channel in range(3)]
    mask = -1
    for plane, table in zip(planes, tables):
        mask &= int.from_bytes(plane.translate(table), "little")
    if not mask:
        return row
    rgb = bytearray(row)
    for channel, plane in enumerate(planes):
        value = int.from_bytes(plane, "little") | mask
        rgb[channel::3] = value.to_bytes(width, "little")
    return bytes(rgb)
