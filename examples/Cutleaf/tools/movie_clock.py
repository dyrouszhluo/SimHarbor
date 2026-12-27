"""Read the presentation clock of one silent, non-fragmented Cutleaf MP4.

FFprobe 4 and 6 can report different format durations for the same Photos
export. AVFoundation applies the edit in movie ticks. Check that interval
independently, without reading sample data or using a decoder's estimate.
"""

import struct
from pathlib import Path

from simharbor.errors import Failure


def _expect(valid):
    if not valid:
        raise Failure("INVALID_MEDIA", "Expected a single-track Cutleaf movie with one continuous edit.", 1)


def _boxes(stream, bounds, *wanted):
    """Index just the requested children. Skip mdat and never trust a child size past its parent."""
    offset, end = bounds
    found = {}
    for _ in range(128):
        if offset == end:
            return found
        _expect(offset + 8 <= end)
        stream.seek(offset)
        size, name = struct.unpack(">I4s", stream.read(8))
        if size == 1:
            _expect(offset + 16 <= end)
            size = struct.unpack(">Q", stream.read(8))[0]
        elif size == 0:
            size = end - offset
        start = stream.tell()
        offset += size
        _expect(start <= offset <= end)
        if name in wanted:
            _expect(name not in found)
            found[name] = (start, offset)
    raise Failure("INVALID_MEDIA", "Too many MP4 boxes in a Cutleaf movie.", 1)


def _header(stream, bounds):
    start, end = bounds
    stream.seek(start)
    data = stream.read(min(36, end - start))
    _expect(data and data[0] in (0, 1))
    return data, data[0]


def presentation(path):
    """Return seconds only when the movie, track and any edit list agree."""
    try:
        with Path(path).open("rb") as stream:
            top = _boxes(stream, (0, stream.seek(0, 2)), b"moov", b"moof")
            _expect(b"moof" not in top)
            movie = _boxes(stream, top[b"moov"], b"mvhd", b"trak")
            track = _boxes(stream, movie[b"trak"], b"tkhd", b"edts")
            data, version = _header(stream, movie[b"mvhd"])
            scale, ticks = struct.unpack_from(">IQ" if version else ">II", data, 20 if version else 12)
            _expect(scale and 0 < ticks <= 600 * scale)
            data, version = _header(stream, track[b"tkhd"])
            (length,) = struct.unpack_from(">Q" if version else ">I", data, 28 if version else 20)
            _expect(length == ticks)
            if b"edts" in track:
                edits = _boxes(stream, track[b"edts"], b"elst")
                data, version = _header(stream, edits[b"elst"])
                count, duration, start, rate = struct.unpack_from(">IQqI" if version else ">IIiI", data, 4)
                _expect(count == 1 and duration == ticks and start >= 0 and rate == 1 << 16)
            return ticks / scale
    except (KeyError, struct.error, OSError):
        raise Failure(
            "INVALID_MEDIA", "Cannot read the movie and track clocks of the Cutleaf export.", 1
        ) from None
