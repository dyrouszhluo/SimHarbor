"""Contract tests for pixelcheck.compare."""

import json
import math
import os
import random
import tempfile
import time
import unittest
from fractions import Fraction
from pathlib import Path

from simharbor.pixelcheck import compare
from simharbor.pngcodec import read_png, write_png

HERE = Path(__file__).resolve().parent
KEYS = {"passed", "changedFraction", "meanError", "size", "referenceSize", "actualSize", "thresholds"}
GREY = (100, 100, 100)


def solid(width, height, colour=GREY):
    return bytearray(bytes(colour) * (width * height))


def fill(rgb, width, box, colour):
    left, top, right, bottom = box
    for y in range(top, bottom):
        rgb[(y * width + left) * 3 : (y * width + right) * 3] = bytes(colour) * (right - left)


def scene(width, height, button=(30, 110, 230), card=(0.1, 0.45, 0.9, 0.65)):
    """A resolution-independent app screen: gradient, header, card, button."""
    rgb = bytearray()
    for y in range(height):
        v = (y + 0.5) / height
        rgb += b"".join(bytes((int(200 + 40 * v), int(215 + 25 * (x + 0.5) / width), 240)) for x in range(width))

    def box(left, top, right, bottom):
        return tuple(round(f * n) for f, n in zip((left, top, right, bottom), (width, height) * 2))

    fill(rgb, width, box(0, 0, 1, 0.1), (40, 44, 52))
    if card:
        fill(rgb, width, box(*card), (90, 60, 50))
    if button:
        fill(rgb, width, box(0.2, 0.75, 0.8, 0.9), button)
    return bytes(rgb)


def noise(seed, width, height):
    rng = random.Random(seed)
    return bytes(rng.randrange(256) for _ in range(width * height * 3))


def area_mean(rgb, dims, size, finish=lambda value: math.floor(value + Fraction(1, 2))):
    """Naive overlap-weighted resize in exact rational arithmetic."""

    def overlaps(source, target):
        step = Fraction(source, target)
        return [
            [
                (i, min(i + 1, (t + 1) * step) - max(i, t * step))
                for i in range(math.floor(t * step), math.ceil((t + 1) * step))
            ]
            for t in range(target)
        ]

    columns, rows = overlaps(dims[0], size[0]), overlaps(dims[1], size[1])
    area = Fraction(dims[0], size[0]) * Fraction(dims[1], size[1])
    return bytes(
        finish(sum(rgb[(y * dims[0] + x) * 3 + channel] * wx * wy for y, wy in row for x, wx in column) / area)
        for row in rows
        for column in columns
        for channel in range(3)
    )


def screen(width, height):
    """Phone-sized scene with varying rows, built cheaply from shared gradient rows."""
    cache = {}
    rows = []
    for y in range(height):
        v = (y + 0.5) / height
        kind = (int(v * 128), v < 0.1, 0.45 <= v < 0.65)
        if kind not in cache:
            level, header, card = kind
            if header:
                row = solid(width, 1, (40, 44, 52))
            else:
                row = bytearray(b"".join(bytes((100 + level, 120 + 100 * x // width, 240)) for x in range(width)))
                if card:
                    fill(row, width, (width // 10, 0, width * 9 // 10, 1), (90, 60, 50))
            cache[kind] = bytes(row)
        rows.append(cache[kind])
    return b"".join(rows)


class Base(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)
        self.heatmap = self.dir / "heat.png"

    def image(self, name, width, height, rgb):
        path = self.dir / name
        write_png(path, width, height, bytes(rgb))
        return path

    def run_pair(self, first, second, dims=(10, 10), other=None, **options):
        """Compare raw pixels; the target size defaults to the first image's size."""
        reference = self.image("reference.png", *dims, first)
        actual = self.image("actual.png", *(other or dims), second)
        options.setdefault("size", dims)
        return compare(reference, actual, self.heatmap, **options)

    def heat_pixels(self):
        width, height, rgb = read_png(self.heatmap)
        return width, height, [tuple(rgb[i : i + 3]) for i in range(0, len(rgb), 3)]


class Metrics(Base):
    def test_identical(self):
        rng = random.Random(1)
        rgb = bytes(rng.randrange(256) for _ in range(300))
        result = self.run_pair(rgb, rgb, tolerance=0, max_fraction=0, max_mean=0)
        self.assertEqual(
            result,
            {
                "passed": True,
                "changedFraction": 0,
                "meanError": 0,
                "size": [10, 10],
                "referenceSize": [10, 10],
                "actualSize": [10, 10],
                "thresholds": {"tolerance": 0, "maxFraction": 0, "maxMean": 0},
            },
        )
        self.assertIs(result["passed"], True)
        width, height, pixels = self.heat_pixels()
        self.assertEqual((width, height), (10, 10))
        self.assertTrue(all(r == g == b for r, g, b in pixels))

    def test_result_shape_and_defaults(self):
        reference = self.image("a.png", 9, 16, solid(9, 16))
        actual = self.image("b.png", 18, 32, solid(18, 32))
        result = compare(reference, actual, self.heatmap)
        self.assertEqual(set(result), KEYS)
        self.assertEqual(
            (result["size"], result["referenceSize"], result["actualSize"]), ([360, 640], [9, 16], [18, 32])
        )
        for key in ("size", "referenceSize", "actualSize"):
            self.assertIs(type(result[key]), list)
        self.assertEqual(result["thresholds"], {"tolerance": 20, "maxFraction": 0.04, "maxMean": 5.0})
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertEqual(read_png(self.heatmap)[:2], (360, 640))

    def test_one_pixel_exact_numbers_and_location(self):
        changed = solid(10, 10)
        changed[(3 * 10 + 7) * 3 : (3 * 10 + 7) * 3 + 3] = bytes((130, 85, 100))
        result = self.run_pair(solid(10, 10), changed)
        self.assertEqual(result["changedFraction"], 0.01)
        self.assertAlmostEqual(result["meanError"], (30 + 15) / 300, places=12)
        self.assertIs(result["passed"], True)
        coloured = [i for i, (r, g, b) in enumerate(self.heat_pixels()[2]) if not r == g == b]
        self.assertEqual(coloured, [37])

    def test_each_channel_both_directions_and_tolerance_boundary(self):
        for channel in range(3):
            for sign in (1, -1):
                for tolerance in (0, 20, 99):
                    for extra in (0, 1):
                        delta = tolerance + extra
                        with self.subTest(channel=channel, sign=sign, delta=delta):
                            changed = solid(10, 10)
                            changed[150 + channel] += sign * delta
                            result = self.run_pair(solid(10, 10), changed, tolerance=tolerance)
                            self.assertEqual(result["changedFraction"], extra / 100)
                            self.assertAlmostEqual(result["meanError"], delta / 300, places=12)
                            coloured = sum(len(set(p)) > 1 for p in self.heat_pixels()[2])
                            self.assertEqual(coloured, extra)

    def test_channel_differences_are_not_summed(self):
        result = self.run_pair(solid(10, 10), solid(10, 10, (120, 80, 120)), max_mean=20)
        self.assertEqual((result["changedFraction"], result["meanError"], result["passed"]), (0, 20, True))

    def test_maximum_difference(self):
        result = self.run_pair(solid(10, 10, (0, 0, 0)), solid(10, 10, (255,) * 3), tolerance=254)
        self.assertEqual((result["changedFraction"], result["meanError"]), (1, 255))
        self.assertIs(result["passed"], False)
        self.assertTrue(all(len(set(p)) > 1 for p in self.heat_pixels()[2]))
        result = self.run_pair(solid(10, 10, (0, 0, 0)), solid(10, 10, (255,) * 3), tolerance=255, max_mean=255)
        self.assertEqual((result["changedFraction"], result["passed"]), (0, True))

    def test_changed_pixels_are_never_grey(self):
        # Every luminance, with small, medium and large differences.
        base = bytes(v for x in range(256) for v in (x, x, x)) * 3
        other = bytes((v + d if v < 128 else v - d) for d in (1, 60, 127) for x in range(256) for v in (x, x, x))
        self.run_pair(base, other, dims=(256, 3), tolerance=0)
        self.assertTrue(all(len(set(p)) > 1 for p in self.heat_pixels()[2]))

    def test_fraction_threshold_alone(self):
        for count, passed in ((4, True), (5, False)):
            with self.subTest(count=count):
                changed = solid(10, 10)
                fill(changed, 10, (0, 0, count, 1), (121, 100, 100))
                result = self.run_pair(solid(10, 10), changed)
                self.assertEqual(result["changedFraction"], count / 100)
                self.assertLess(result["meanError"], 5)
                self.assertIs(result["passed"], passed)

    def test_mean_threshold_alone(self):
        for delta, passed in ((5, True), (6, False)):
            with self.subTest(delta=delta):
                result = self.run_pair(solid(10, 10), solid(10, 10, (100 + delta,) * 3))
                self.assertEqual((result["changedFraction"], result["meanError"]), (0, delta))
                self.assertIs(result["passed"], passed)

    def test_symmetric_and_deterministic(self):
        rng = random.Random(5)
        first, second = (bytes(rng.randrange(256) for _ in range(30 * 20 * 3)) for _ in range(2))
        for size in ((30, 20), (13, 27)):
            with self.subTest(size=size):
                forward = self.run_pair(first, second, dims=(30, 20), size=size)
                heat = self.heatmap.read_bytes()
                self.assertEqual(self.run_pair(first, second, dims=(30, 20), size=size), forward)
                self.assertEqual(self.heatmap.read_bytes(), heat)
                backward = self.run_pair(second, first, dims=(30, 20), size=size)
                for key in ("changedFraction", "meanError", "passed"):
                    self.assertEqual(forward[key], backward[key])

    def test_limits_are_inclusive_at_the_measured_value(self):
        changed = bytearray(solid(3, 1))
        changed[0] = 201
        measured = self.run_pair(solid(3, 1), changed, (3, 1), max_fraction=1, max_mean=255)
        fraction, mean = measured["changedFraction"], measured["meanError"]
        self.assertEqual(fraction, 1 / 3)
        self.assertAlmostEqual(mean, 101 / 9, places=12)
        for options, passed in (
            ({"max_fraction": fraction, "max_mean": mean}, True),
            ({"max_fraction": math.nextafter(fraction, 0), "max_mean": mean}, False),
            ({"max_fraction": fraction, "max_mean": math.nextafter(mean, 0)}, False),
        ):
            with self.subTest(**options):
                result = self.run_pair(solid(3, 1), changed, (3, 1), **options)
                self.assertIs(result["passed"], passed)


class Heatmap(Base):
    def test_unchanged_light_pixels_are_dimmed_grey(self):
        for colour in ((255, 255, 255), (200, 200, 200), (180, 220, 240)):
            with self.subTest(colour=colour):
                self.run_pair(solid(4, 4, colour), solid(4, 4, colour), (4, 4))
                red, green, blue = colour
                original = (299 * red + 587 * green + 114 * blue) / 1000
                for r, g, b in self.heat_pixels()[2]:
                    self.assertTrue(r == g == b, (r, g, b))
                    self.assertLess(r, original - 20)

    def test_large_differences_stand_out_from_marginal_ones(self):
        changed = solid(3, 1)
        changed[0] += 21
        changed[3] += 155
        self.run_pair(solid(3, 1), changed, (3, 1))
        marginal, large, same = self.heat_pixels()[2]
        self.assertEqual(len(set(same)), 1)
        for pixel in (marginal, large):
            self.assertGreater(len(set(pixel)), 1)
        self.assertGreaterEqual(max(abs(a - b) for a, b in zip(marginal, large)), 64)


class Resampling(Base):
    def assert_exact(self, source, dims, size):
        """compare() must resample ``source`` to exactly the naive area mean."""
        expected = area_mean(source, dims, size)
        for swapped in (False, True):
            reference = self.image("reference.png", *size, expected)
            actual = self.image("actual.png", *dims, source)
            pair = (actual, reference) if swapped else (reference, actual)
            result = compare(*pair, self.heatmap, size=size, tolerance=0)
            self.assertEqual(result["meanError"], 0)

    def test_area_average_is_exact_and_rounded_to_nearest(self):
        # Odd source areas make exact .5 ties impossible.
        cases = {
            "integer downscale": ((15, 9), (5, 3)),
            "uneven integer downscale": ((21, 25), (7, 5)),
            "fractional downscale": ((17, 13), (7, 5)),
            "upscale": ((5, 3), (13, 11)),
            "upscale beyond one strip": ((5, 3), (7, 131)),
            "wider and shorter": ((5, 21), (13, 7)),
            "narrower and taller": ((23, 5), (9, 11)),
        }
        for seed, (name, (dims, size)) in enumerate(cases.items()):
            with self.subTest(name, dims=dims, size=size):
                source = noise(seed, *dims)
                # The fixture must be able to tell rounding from truncation.
                self.assertNotEqual(area_mean(source, dims, size), area_mean(source, dims, size, math.floor))
                self.assert_exact(source, dims, size)

    def test_extreme_aspect_ratios_and_single_pixels(self):
        for dims, size in (
            ((1, 301), (36, 64)),
            ((301, 1), (36, 64)),
            ((1, 1), (36, 64)),
            ((9, 33), (1, 64)),
            ((33, 9), (64, 1)),
        ):
            with self.subTest(dims=dims, size=size):
                self.assert_exact(noise(sum(dims), *dims), dims, size)
        for dims in ((1, 300), (300, 1)):
            with self.subTest(dims=dims):
                result = self.run_pair(solid(36, 64), solid(*dims), (36, 64), dims, tolerance=0)
                self.assertEqual((result["meanError"], result["actualSize"]), (0, list(dims)))

    def test_solid_colour_is_exact_at_any_scale(self):
        colour = (1, 127, 254)
        for dims in ((1, 1), (7, 3), (50, 90), (101, 211), (37, 64)):
            for size in ((37, 64), (64, 37), (1, 1)):
                with self.subTest(dims=dims, size=size):
                    result = self.run_pair(
                        solid(*size, colour),
                        solid(*dims, colour),
                        size,
                        dims,
                        tolerance=0,
                        max_fraction=0,
                        max_mean=0,
                    )
                    self.assertEqual((result["passed"], result["meanError"]), (True, 0))
                    self.assertEqual(result["actualSize"], list(dims))

    def test_same_scene_across_resolutions_passes(self):
        reference = scene(180, 320)
        for other in ((360, 640), (322, 699), (270, 480), (90, 160)):
            with self.subTest(other=other):
                result = self.run_pair(reference, scene(*other), (180, 320), other)
                self.assertIs(result["passed"], True, result)

    def test_both_inputs_scaled(self):
        result = self.run_pair(scene(393, 760), scene(360, 720), (393, 760), (360, 720), size=(180, 320))
        self.assertIs(result["passed"], True, result)

    def test_real_differences_fail(self):
        reference = scene(180, 320)
        cases = {
            "missing card": scene(270, 480, card=None),
            "moved card": scene(270, 480, card=(0.1, 0.2, 0.9, 0.4)),
            "recoloured button": scene(270, 480, button=(220, 50, 40)),
            "missing button": scene(270, 480, button=None),
            "blank": bytes(solid(270, 480, (255, 255, 255))),
        }
        for name, actual in cases.items():
            with self.subTest(name):
                result = self.run_pair(reference, actual, (180, 320), (270, 480))
                self.assertIs(result["passed"], False, result)
                self.assertGreater(result["changedFraction"], 0.04)

    def test_orientation_is_preserved(self):
        # Opposite corners differ, so flips or transposition cannot go unnoticed.
        small = solid(20, 40, (255, 255, 255))
        fill(small, 20, (0, 0, 10, 10), (255, 0, 0))
        fill(small, 20, (10, 30, 20, 40), (0, 0, 255))
        large = solid(60, 120, (255, 255, 255))
        fill(large, 60, (0, 0, 30, 30), (255, 0, 0))
        fill(large, 60, (30, 90, 60, 120), (0, 0, 255))
        self.assertIs(self.run_pair(small, large, (20, 40), (60, 120))["passed"], True)

    def test_phone_screenshot_performance(self):
        # Rows repeat, so the fixtures are cheap; the limit only catches gross regressions.
        width, height = 1290, 2796
        row = bytes((x * k) & 255 for x in range(width) for k in (1, 2, 3))
        path = self.image("big.png", width, height, row * height)
        started = time.perf_counter()
        result = compare(path, path, self.heatmap)
        self.assertLess(time.perf_counter() - started, 20)
        self.assertEqual((result["passed"], result["referenceSize"]), (True, [width, height]))

    def test_two_phone_resolutions_performance(self):
        reference = self.image("reference.png", 1290, 2796, screen(1290, 2796))
        actual = self.image("actual.png", 1080, 2340, screen(1080, 2340))
        started = time.perf_counter()
        result = compare(reference, actual, self.heatmap)
        self.assertLess(time.perf_counter() - started, 20)
        self.assertIs(result["passed"], True, result)


class Safety(Base):
    def setUp(self):
        super().setUp()
        self.reference = self.image("reference.png", 4, 4, solid(4, 4))
        self.actual = self.image("actual.png", 4, 4, solid(4, 4, (0, 0, 0)))

    def test_invalid_options(self):
        nan, inf = math.nan, math.inf
        cases = {
            "size": (
                None,
                4,
                "44",
                (),
                (4,),
                (4, 4, 4),
                (0, 4),
                (4, 0),
                (-1, 4),
                (4, -1),
                (4097, 4),
                (4, 4097),
                (4.0, 4),
                (True, 4),
                (4, True),
                ("4", 4),
                (nan, 4),
            ),
            "tolerance": (-1, 256, 20.0, True, False, None, "20", nan, inf),
            "max_fraction": (-0.01, 1.01, nan, inf, -inf, True, False, None, "0.1"),
            "max_mean": (-0.01, 255.01, nan, inf, -inf, True, False, None, "5"),
        }
        absent = self.dir / "absent.png"
        for name, values in cases.items():
            for value in values:
                with self.subTest(option=name, value=value):
                    options = {"size": (4, 4), name: value}
                    # Absent inputs would raise FileNotFoundError if touched first.
                    with self.assertRaises(ValueError):
                        compare(absent, absent, self.heatmap, **options)
                    self.assertFalse(self.heatmap.exists())

    def test_extreme_valid_options(self):
        for options in (
            {"tolerance": 0, "max_fraction": 0, "max_mean": 0},
            {"tolerance": 255, "max_fraction": 1, "max_mean": 255},
            {"max_fraction": 1.0, "max_mean": 255.0},
            {"size": (1, 1)},
        ):
            with self.subTest(options=options):
                compare(self.reference, self.actual, self.heatmap, **{"size": (4, 4), **options})

    def test_heatmap_must_not_overwrite_an_input(self):
        before = self.reference.read_bytes(), self.actual.read_bytes()
        (self.dir / "sub").mkdir()
        for source in (self.reference, self.actual):
            symlink = self.dir / ("symlink-" + source.name)
            symlink.symlink_to(source)
            hardlink = self.dir / ("hardlink-" + source.name)
            os.link(source, hardlink)
            dotted = self.dir / "sub" / ".." / source.name
            for target in (source, dotted, symlink, hardlink):
                with self.subTest(source=source.name, target=target.name):
                    with self.assertRaises(ValueError):
                        compare(self.reference, self.actual, target, size=(4, 4))
                    self.assertEqual((self.reference.read_bytes(), self.actual.read_bytes()), before)
            # The aliased path may equally be the input.
            pair = [symlink if p == source else p for p in (self.reference, self.actual)]
            with self.assertRaises(ValueError):
                compare(*pair, source, size=(4, 4))
            self.assertEqual((self.reference.read_bytes(), self.actual.read_bytes()), before)

    def test_unreadable_input_leaves_no_heatmap(self):
        corrupt = self.dir / "corrupt.png"
        corrupt.write_bytes(self.actual.read_bytes()[:-20])
        for bad in (corrupt, self.dir / "absent.png", self.dir):
            for pair in ((self.reference, bad), (bad, self.actual)):
                for existing in (False, True):
                    with self.subTest(bad=bad.name, first=pair[0] is bad, existing=existing):
                        if existing:
                            self.heatmap.write_bytes(b"previous")
                        with self.assertRaises((ValueError, OSError)):
                            compare(*pair, self.heatmap, size=(4, 4))
                        if existing:
                            self.assertEqual(self.heatmap.read_bytes(), b"previous")
                            self.heatmap.unlink()
                        else:
                            self.assertFalse(self.heatmap.exists())

    def test_existing_heatmap_is_replaced_and_inputs_untouched(self):
        before = self.reference.read_bytes(), self.actual.read_bytes()
        self.heatmap.write_bytes(b"previous")
        result = compare(self.reference, self.actual, self.heatmap, size=(4, 4))
        self.assertIs(result["passed"], False)
        self.assertEqual(read_png(self.heatmap)[:2], (4, 4))
        self.assertEqual((self.reference.read_bytes(), self.actual.read_bytes()), before)
        self.assertEqual({p.name for p in self.dir.iterdir()}, {"reference.png", "actual.png", "heat.png"})

    def test_string_paths(self):
        result = compare(str(self.reference), str(self.actual), str(self.heatmap), size=(4, 4))
        self.assertEqual(result["changedFraction"], 1)
        self.assertEqual(read_png(self.heatmap)[:2], (4, 4))
        with self.assertRaises(ValueError):
            compare(str(self.reference), str(self.actual), str(self.actual), size=(4, 4))

    def test_case_alias_of_an_input_is_rejected(self):
        aliases = [self.dir / path.name.upper() for path in (self.reference, self.actual)]
        if not all(alias.exists() for alias in aliases):
            self.skipTest("filesystem is case-sensitive")
        before = self.reference.read_bytes(), self.actual.read_bytes()
        for alias in aliases:
            with self.subTest(alias=alias.name):
                with self.assertRaises(ValueError):
                    compare(self.reference, self.actual, alias, size=(4, 4))
                self.assertEqual((self.reference.read_bytes(), self.actual.read_bytes()), before)

    def test_unwritable_heatmap_leaves_directory_unchanged(self):
        taken = self.dir / "taken"
        taken.mkdir()
        (taken / "keep").write_bytes(b"keep")

        def snapshot():
            return {
                str(p.relative_to(self.dir)): p.read_bytes() if p.is_file() else None for p in self.dir.rglob("*")
            }

        before = snapshot()
        for target in (self.dir / "missing" / "heat.png", taken):
            with self.subTest(target=target.name):
                with self.assertRaises((ValueError, OSError)):
                    compare(self.reference, self.actual, target, size=(4, 4))
                self.assertEqual(snapshot(), before)

    def test_wrong_path_types(self):
        for position in range(3):
            for bad in (None, 5):
                with self.subTest(position=position, bad=bad):
                    paths = [self.reference, self.actual, self.heatmap]
                    paths[position] = bad
                    with self.assertRaises(ValueError):
                        compare(*paths, size=(4, 4))
                    self.assertFalse(self.heatmap.exists())


if __name__ == "__main__":
    unittest.main()
