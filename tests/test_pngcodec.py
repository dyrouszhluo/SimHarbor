"""Contract tests for pngcodec, using an independent PNG encoder and parser."""

import os
import random
import struct
import tempfile
import threading
import tracemalloc
import unittest
import zlib
from pathlib import Path

from simharbor.pngcodec import read_png, write_png

HERE = Path(__file__).resolve().parent
SIGNATURE = b"\x89PNG\r\n\x1a\n"
ERRORS = (ValueError, OSError)


def chunk(kind, data=b""):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def ihdr(width, height, depth=8, colour=2, compression=0, filtering=0, interlace=0):
    return chunk(
        b"IHDR", struct.pack(">IIBBBBB", width, height, depth, colour, compression, filtering, interlace)
    )


def paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def filter_rows(width, height, channels, pixels, filters):
    """Forward-filter rows naively; row y uses filters[y % len(filters)]."""
    stride = width * channels
    out = bytearray()
    prior = bytes(stride)
    for y in range(height):
        row = pixels[y * stride : (y + 1) * stride]
        kind = filters[y % len(filters)]
        out.append(kind)
        for i, value in enumerate(row):
            a = row[i - channels] if i >= channels else 0
            b = prior[i]
            c = prior[i - channels] if i >= channels else 0
            predictor = (0, a, b, (a + b) // 2, paeth(a, b, c))[kind]
            out.append((value - predictor) & 255)
        prior = row
    return bytes(out)


def make_png(width, height, pixels, channels=3, filters=(0,), before=(), after=(), splits=1):
    packed = zlib.compress(filter_rows(width, height, channels, pixels, filters))
    step = max(1, -(-len(packed) // splits))
    idats = [chunk(b"IDAT", packed[i : i + step]) for i in range(0, len(packed), step)]
    return b"".join(
        [
            SIGNATURE,
            ihdr(width, height, colour=2 if channels == 3 else 6),
            *before,
            *idats,
            *after,
            chunk(b"IEND"),
        ]
    )


def on_white(rgba):
    out = bytearray()
    for i in range(0, len(rgba), 4):
        a = rgba[i + 3]
        # Exact integer rounding; a tie is impossible because 255 is odd.
        out += bytes((2 * (c * a + 255 * (255 - a)) + 255) // 510 for c in rgba[i : i + 3])
    return bytes(out)


def flat_rows(rng, width, height, channels):
    """Flat spans over several rows, broken by single pixels and partial repeats."""

    def colour():
        # Black matters: only a black span lets a repeat start at column 0.
        if rng.random() < 0.3:
            return bytes(channels)
        return bytes(rng.randrange(256) for _ in range(channels))

    def span(row):
        start = rng.randrange(width)
        return start, min(width, start + rng.randrange(1, width))

    row = []
    while len(row) < width:
        row += [colour()] * rng.randrange(17, 70)
    del row[width:]
    out = bytearray()
    for _ in range(height):
        out += b"".join(row)
        row = list(row)
        change = rng.randrange(4)
        if change == 0:  # isolated pixels, sometimes in the edge columns
            for x in (rng.randrange(width), rng.choice((0, width - 1))):
                row[x] = colour()
        elif change == 1:  # repaint a span, leaving the rest as a partial repeat
            start, end = span(row)
            row[start:end] = [colour()] * (end - start)
        elif change == 2:  # shift an edge by one pixel
            row = row[:1] + row[:-1]
    return bytes(out)


def parse_png(data):
    """Independent decoder for 8-bit RGB PNG files; asserts well-formedness."""
    assert data[:8] == SIGNATURE
    chunks, pos = [], 8
    while pos < len(data):
        size, kind = struct.unpack(">I4s", data[pos : pos + 8])
        body = data[pos + 8 : pos + 8 + size]
        assert len(body) == size
        assert data[pos + 8 + size : pos + 12 + size] == struct.pack(">I", zlib.crc32(kind + body))
        chunks.append((kind, body))
        pos += 12 + size
    assert chunks[0][0] == b"IHDR" and chunks[-1] == (b"IEND", b"")
    width, height, *mode = struct.unpack(">IIBBBBB", chunks[0][1])
    assert mode == [8, 2, 0, 0, 0], mode
    raw = zlib.decompress(b"".join(body for kind, body in chunks if kind == b"IDAT"))
    stride = width * 3
    assert len(raw) == height * (stride + 1)
    out, prior = bytearray(), bytes(stride)
    for y in range(height):
        kind, *line = raw[y * (stride + 1) : (y + 1) * (stride + 1)]
        row = bytearray()
        for i, value in enumerate(line):
            a = row[i - 3] if i >= 3 else 0
            c = prior[i - 3] if i >= 3 else 0
            predictor = (0, a, prior[i], (a + prior[i]) // 2, paeth(a, prior[i], c))[kind]
            row.append((value + predictor) & 255)
        out += row
        prior = row
    return width, height, bytes(out)


class Base(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)

    def read(self, data):
        path = self.dir / "in.png"
        path.write_bytes(data)
        return read_png(path)

    def rejects(self, data):
        with self.assertRaises(ERRORS):
            self.read(data)


class ReadValid(Base):
    SHAPES = ((1, 1), (1, 9), (9, 1), (2, 3), (3, 2), (17, 13))

    def test_every_filter_shape_and_colour_type(self):
        rng = random.Random(1)
        for channels in (3, 4):
            for width, height in self.SHAPES:
                pixels = bytes(rng.randrange(256) for _ in range(width * height * channels))
                expected = pixels if channels == 3 else on_white(pixels)
                for filters in ((0,), (1,), (2,), (3,), (4,), (4, 3, 2, 1, 0), (0, 1, 2, 3, 4)):
                    with self.subTest(channels=channels, size=(width, height), filters=filters):
                        result = self.read(make_png(width, height, pixels, channels, filters))
                        self.assertEqual(result, (width, height, expected))
                        self.assertIsInstance(result[2], bytes)

    def test_smooth_and_extreme_values(self):
        gradient = bytes((x * 9 + y * 5 + c * 40) & 255 for y in range(12) for x in range(20) for c in range(3))
        extremes = bytes(random.Random(2).choices((0, 1, 127, 128, 254, 255), k=720))
        # A tiny alphabet makes ties between Paeth candidates frequent.
        ties = bytes(random.Random(5).choices(range(7), k=720))
        for pixels in (gradient, extremes, ties):
            for kind in range(5):
                with self.subTest(filter=kind):
                    self.assertEqual(self.read(make_png(20, 12, pixels, 3, (kind,)))[2], pixels)

    def test_long_flat_runs_under_average_and_paeth(self):
        rng = random.Random(6)
        for channels in (3, 4):
            for width in (17, 18, 33, 64, 127, 200):
                for trial in range(4):
                    pixels = flat_rows(rng, width, 12, channels)
                    expected = pixels if channels == 3 else on_white(pixels)
                    for filters in ((4,), (3,), (1, 4, 4, 3, 4, 2)):
                        with self.subTest(channels=channels, width=width, trial=trial, filters=filters):
                            data = make_png(width, 12, pixels, channels, filters)
                            self.assertEqual(self.read(data)[2], expected)

    def test_flat_runs_at_row_edges_and_whole_rows(self):
        width = 80
        for channels in (3, 4):
            black, grey, red = (bytes((v,) * channels) for v in (0, 90, 200))
            rows = {
                "from column 0": (black * 50 + red * 30, black * 50 + grey * 30),
                "to last column": (red * 30 + grey * 50, black * 30 + grey * 50),
                "both edges": (black * 30 + red + black * 49, black * 30 + grey + black * 49),
                "whole row black": (black * width, black * width),
                "whole row colour": (grey * width, grey * width),
                "whole row new colour": (grey * width, red * width),
                "exact repeat": (black * 40 + red * 40,) * 2,
            }
            for name, (first, second) in rows.items():
                pixels = first + second + second + first
                expected = pixels if channels == 3 else on_white(pixels)
                for kind in (3, 4):
                    with self.subTest(name, channels=channels, filter=kind):
                        data = make_png(width, 4, pixels, channels, (kind,))
                        self.assertEqual(self.read(data)[2], expected)

    def test_alpha_mixed_and_uniform_within_rows(self):
        rng = random.Random(7)
        width = 40
        alphas = [
            [rng.choice((0, 255, 1, 127, 128, 254)) for _ in range(width)],
            [0] * 20 + [255] * 20,
            [255] * 39 + [128],
            [128] + [0] * 39,
        ]
        alphas += [[a] * width for a in (1, 77, 127, 128, 254, 0, 255)]
        rgba = bytes(
            v
            for row in alphas
            for a in row
            for v in (rng.randrange(256), rng.randrange(256), rng.randrange(256), a)
        )
        for kind in (0, 4):
            with self.subTest(filter=kind):
                data = make_png(width, len(alphas), rgba, 4, (kind,))
                self.assertEqual(self.read(data)[2], on_white(rgba))

    def test_suggested_palette_is_ignored(self):
        pixels = bytes(range(12))
        for entries in (1, 256):
            palette = [chunk(b"PLTE", bytes(3 * entries))]
            with self.subTest(entries=entries):
                self.assertEqual(self.read(make_png(2, 2, pixels, before=palette)), (2, 2, pixels))

    def test_alpha_rounding_is_exact_for_all_pairs(self):
        rgba = bytes(v for a in range(256) for c in range(256) for v in (c, 255 - c, 0, a))
        self.assertEqual(self.read(make_png(256, 256, rgba, 4))[2], on_white(rgba))

    def test_transparent_is_white_and_opaque_is_unchanged(self):
        rgba = bytes((10, 20, 30, 0, 10, 20, 30, 255))
        self.assertEqual(self.read(make_png(2, 1, rgba, 4))[2], bytes((255, 255, 255, 10, 20, 30)))

    def test_split_and_empty_idats(self):
        pixels = bytes(random.Random(3).choices(range(256), k=300))
        self.assertEqual(self.read(make_png(10, 10, pixels, splits=10**6))[2], pixels)
        empty = make_png(10, 10, pixels, before=[chunk(b"IDAT")], after=[chunk(b"IDAT")])
        self.assertEqual(self.read(empty)[2], pixels)

    def test_ancillary_chunks_do_not_affect_pixels(self):
        pixels = bytes(range(12))
        before = [
            chunk(b"gAMA", struct.pack(">I", 100000)),
            chunk(b"sRGB", b"\0"),
            chunk(b"pHYs", struct.pack(">IIB", 1, 1, 0)),
            chunk(b"vpAg", b"private"),
        ]
        profile = [chunk(b"iCCP", b"p\0\0" + zlib.compress(b"not a real profile"))]
        after = [chunk(b"tEXt", b"Comment\0hello"), chunk(b"zzZz", b"")]
        for extra in (before, profile):
            self.assertEqual(self.read(make_png(2, 2, pixels, before=extra, after=after)), (2, 2, pixels))

    def test_rgb_colour_key_is_honoured_or_rejected(self):
        pixels = bytes((1, 2, 3, 4, 5, 6))
        data = make_png(2, 1, pixels, before=[chunk(b"tRNS", struct.pack(">HHH", 1, 2, 3))])
        try:
            result = self.read(data)
        except ValueError:
            return
        self.assertEqual(result, (2, 1, bytes((255, 255, 255, 4, 5, 6))))

    def test_maximum_supported_size(self):
        # 4096x4096 of zeros, unfiltered; streamed so the fixture itself stays small.
        row = bytes(1 + 4096 * 3)
        packer = zlib.compressobj(1)
        packed = b"".join(packer.compress(row * 64) for _ in range(64)) + packer.flush()
        width, height, rgb = self.read(SIGNATURE + ihdr(4096, 4096) + chunk(b"IDAT", packed) + chunk(b"IEND"))
        self.assertEqual((width, height, len(rgb)), (4096, 4096, 4096 * 4096 * 3))
        self.assertEqual(rgb.count(0), len(rgb))


class ReadInvalid(Base):
    def setUp(self):
        super().setUp()
        self.raw = filter_rows(2, 2, 3, bytes(range(12)), (0,))
        self.idat = chunk(b"IDAT", zlib.compress(self.raw))
        self.end = chunk(b"IEND")

    def build(self, *parts):
        return SIGNATURE + b"".join(parts)

    def with_stream(self, stream):
        return self.build(ihdr(2, 2), chunk(b"IDAT", stream), self.end)

    def test_fixture_is_valid(self):
        self.assertEqual(self.read(self.build(ihdr(2, 2), self.idat, self.end)), (2, 2, bytes(range(12))))

    def test_missing_file_and_directory(self):
        for path in (self.dir / "absent.png", self.dir):
            with self.subTest(path=path.name), self.assertRaises(ERRORS):
                read_png(path)

    def test_truncation_at_every_byte(self):
        data = self.build(ihdr(2, 2), chunk(b"tEXt", b"k\0v"), self.idat, self.end)
        for length in range(len(data)):
            with self.subTest(length=length):
                self.rejects(data[:length])

    def test_any_single_byte_corruption_is_detected(self):
        data = self.build(ihdr(2, 2), chunk(b"tEXt", b"k\0v"), self.idat, self.end)
        for index in range(len(data)):
            with self.subTest(index=index):
                broken = bytearray(data)
                broken[index] ^= 0x01
                self.rejects(bytes(broken))

    def test_unsupported_headers(self):
        cases = {
            "zero width": ihdr(0, 2),
            "zero height": ihdr(2, 0),
            "compression": ihdr(2, 2, compression=1),
            "filter method": ihdr(2, 2, filtering=1),
            "interlaced": ihdr(2, 2, interlace=1),
            "interlace": ihdr(2, 2, interlace=2),
            "short": chunk(b"IHDR", bytes(12)),
            "long": chunk(b"IHDR", struct.pack(">IIBBBBBB", 2, 2, 8, 2, 0, 0, 0, 0)),
        }
        cases.update({"depth %d" % d: ihdr(2, 2, depth=d) for d in (0, 1, 2, 4, 16)})
        cases.update({"colour %d" % c: ihdr(2, 2, colour=c) for c in (0, 1, 3, 4, 5, 7)})
        for name, header in cases.items():
            with self.subTest(name):
                self.rejects(self.build(header, self.idat, self.end))

    def test_chunk_order_and_presence(self):
        head, idat, end = ihdr(2, 2), self.idat, self.end
        packed = zlib.compress(self.raw)
        first, second = chunk(b"IDAT", packed[:5]), chunk(b"IDAT", packed[5:])
        text = chunk(b"tEXt", b"k\0v")
        cases = {
            "empty": (),
            "no IHDR": (idat, end),
            "IHDR not first": (text, head, idat, end),
            "duplicate IHDR": (head, head, idat, end),
            "late IHDR": (head, idat, head, end),
            "no IDAT": (head, end),
            "only empty IDAT": (head, chunk(b"IDAT"), end),
            "no IEND": (head, idat),
            "split IDAT run": (head, first, text, second, end),
            "non-empty IEND": (head, idat, chunk(b"IEND", b"x")),
            "duplicate IEND": (head, idat, end, end),
            "trailing bytes": (head, idat, end, b"\0"),
            "trailing chunk": (head, idat, end, text),
            "unknown critical": (head, chunk(b"ABCD", b""), idat, end),
            "unknown critical after IDAT": (head, idat, chunk(b"ABCD", b""), end),
            "non-letter type": (head, chunk(b"a1Cd", b""), idat, end),
            "second image stream": (head, idat, idat, end),
        }
        for name, parts in cases.items():
            with self.subTest(name):
                self.rejects(self.build(*parts))

    def test_bad_palette(self):
        head, idat, end = ihdr(2, 2), self.idat, self.end
        palette = chunk(b"PLTE", bytes(3))
        cases = {
            "duplicate": (palette, palette, idat),
            "after IDAT": (idat, palette),
            "empty": (chunk(b"PLTE"), idat),
            "257 entries": (chunk(b"PLTE", bytes(771)), idat),
        }
        cases.update({"length %d" % n: (chunk(b"PLTE", bytes(n)), idat) for n in (1, 2, 4, 767)})
        for name, parts in cases.items():
            with self.subTest(name):
                self.rejects(self.build(head, *parts, end))

    def test_reserved_chunk_type_letter(self):
        extra = chunk(b"text", b"k\0v")
        for parts in ((extra, self.idat), (self.idat, extra)):
            with self.subTest(first=parts[0][4:8]):
                self.rejects(self.build(ihdr(2, 2), *parts, self.end))

    def test_pixel_count_limit(self):
        self.assert_bounded_rejection(self.build(ihdr(16384, 16384), self.idat, self.end), 4 << 20)
        # Complete image data, so only the limit can reject one column too many.
        row = bytes(1 + 4097 * 3)
        packer = zlib.compressobj(1)
        packed = b"".join(packer.compress(row * 64) for _ in range(64)) + packer.flush()
        self.assert_bounded_rejection(self.build(ihdr(4097, 4096), chunk(b"IDAT", packed), self.end), 4 << 20)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs os.mkfifo")
    def test_fifo_is_rejected_without_hanging(self):
        path = self.dir / "pipe.png"
        os.mkfifo(path)
        raised = []

        def attempt():
            try:
                read_png(path)
            except BaseException as error:
                raised.append(error)

        thread = threading.Thread(target=attempt, daemon=True)
        thread.start()
        thread.join(2)
        hung = thread.is_alive()
        if hung:  # release a reader blocked in open() before cleaning up
            os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
            thread.join(2)
        self.assertFalse(hung, "read_png blocked on a FIFO")
        self.assertIsInstance(raised[0] if raised else None, ERRORS)

    def test_non_path_argument(self):
        for path in (None, 1.5, object()):
            with self.subTest(path=type(path).__name__), self.assertRaises(ValueError):
                read_png(path)

    def test_oversized_chunk_length(self):
        for length in (2**31 - 1, 2**31, 2**32 - 1):
            with self.subTest(length=length):
                self.rejects(self.build(ihdr(2, 2), struct.pack(">I", length) + b"IDAT", b"data"))

    def test_trns_is_illegal_with_rgba(self):
        self.rejects(make_png(1, 1, bytes(4), 4, before=[chunk(b"tRNS", struct.pack(">HHH", 0, 0, 0))]))

    def test_duplicate_or_late_trns(self):
        key = chunk(b"tRNS", struct.pack(">HHH", 0, 0, 0))
        for name, parts in {"duplicate": (key, key, self.idat), "late": (self.idat, key)}.items():
            with self.subTest(name):
                self.rejects(self.build(ihdr(2, 2), *parts, self.end))

    def test_bad_filter_bytes(self):
        for value in (5, 6, 127, 255):
            for row in (0, 1):
                with self.subTest(value=value, row=row):
                    raw = bytearray(self.raw)
                    raw[row * 7] = value
                    self.rejects(self.with_stream(zlib.compress(bytes(raw))))

    def test_bad_compressed_data(self):
        good = zlib.compress(self.raw)
        raw_deflate = zlib.compressobj(wbits=-15)
        cases = {
            "one byte short": zlib.compress(self.raw[:-1]),
            "row short": zlib.compress(self.raw[:-7]),
            "empty": zlib.compress(b""),
            "one byte excess": zlib.compress(self.raw + b"\0"),
            "row excess": zlib.compress(self.raw + bytes(7)),
            "missing checksum": good[:-4],
            "partial checksum": good[:-1],
            "bad checksum": good[:-1] + bytes([good[-1] ^ 1]),
            "garbage after": good + b"\0",
            "second stream": good + good,
            "not zlib": b"this is not zlib data",
            "raw deflate": raw_deflate.compress(self.raw) + raw_deflate.flush(),
        }
        for name, stream in cases.items():
            with self.subTest(name):
                self.rejects(self.with_stream(stream))

    def assert_bounded_rejection(self, data, limit):
        path = self.dir / "in.png"
        path.write_bytes(data)
        tracemalloc.start()
        try:
            with self.assertRaises(ERRORS):
                read_png(path)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, limit)

    def test_huge_declared_dimensions_do_not_allocate(self):
        top = 2**31 - 1
        for size in ((top, top), (top, 1), (1, top), (2**32 - 1, 1), (100000, 100000)):
            with self.subTest(size=size):
                self.assert_bounded_rejection(self.build(ihdr(*size), self.idat, self.end), 4 << 20)

    def test_decompression_bomb_is_bounded(self):
        packer = zlib.compressobj(9)
        block = bytes(1 << 20)
        packed = b"".join(packer.compress(block) for _ in range(64)) + packer.flush()
        # 64 MiB of output behind a 2x2 header.
        self.assert_bounded_rejection(self.with_stream(packed), 8 << 20)


class Write(Base):
    def test_output_is_valid_and_round_trips(self):
        rng = random.Random(4)
        for width, height in ReadValid.SHAPES + ((64, 40),):
            with self.subTest(size=(width, height)):
                rgb = bytes(rng.randrange(256) for _ in range(width * height * 3))
                path = self.dir / "out.png"
                self.assertIsNone(write_png(path, width, height, rgb))
                self.assertEqual(parse_png(path.read_bytes()), (width, height, rgb))
                self.assertEqual(read_png(path), (width, height, rgb))
                self.assertEqual([p.name for p in self.dir.iterdir()], ["out.png"])

    def test_invalid_arguments_leave_target_untouched(self):
        cases = (
            (0, 1, b""),
            (1, 0, b""),
            (-1, 1, bytes(3)),
            (-1, -1, bytes(3)),
            (1, 1, bytes(2)),
            (1, 1, bytes(4)),
            (2, 1, bytes(3)),
            (1, 1, b""),
            (2**31, 1, bytes(3)),
        )
        for existing in (None, b"keep me"):
            for case in cases:
                with self.subTest(existing=existing, size=case[:2], length=len(case[2])):
                    path = self.dir / "out.png"
                    if existing:
                        path.write_bytes(existing)
                    with self.assertRaises(ValueError):
                        write_png(path, *case)
                    if existing:
                        self.assertEqual(path.read_bytes(), existing)
                    self.assertEqual(len(list(self.dir.iterdir())), 1 if existing else 0)

    def test_wrong_argument_types(self):
        path = self.dir / "out.png"
        cases = [(path, bad, 1, bytes(3)) for bad in (True, 1.0, "1", None)]
        cases += [(path, 1, bad, bytes(3)) for bad in (True, 1.0, "1", None)]
        cases += [(path, 1, 1, bad) for bad in ("abc", [0, 0, 0], (0, 0, 0), 3, None)]
        cases += [(bad, 1, 1, bytes(3)) for bad in (None, 1.5, object())]
        for index, case in enumerate(cases):
            with self.subTest(index=index, case=case[1:]), self.assertRaises(ValueError):
                write_png(*case)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_unwritable_destination(self):
        directory = self.dir / "folder"
        directory.mkdir()
        for path in (self.dir / "absent" / "out.png", directory):
            with self.subTest(path=path.name), self.assertRaises(ERRORS):
                write_png(path, 1, 1, bytes(3))
        self.assertEqual([p.name for p in self.dir.iterdir()], ["folder"])
        self.assertEqual(list(directory.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
