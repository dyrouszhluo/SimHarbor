"""Compare two mobile content screenshots and render a difference heatmap.

Pure standard library. System bars must already be cropped from both inputs.
"""

import os
import sys
from array import array
from operator import sub
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

from .pngcodec import read_png, write_png

MAX_SIDE = 4096
MAX_PIXELS = MAX_SIDE * MAX_SIDE  # keeps weighted sums inside 32-bit lanes
_STRIP_ROWS = 64  # output rows resampled at a time, bounds memory
_LANE = array("I").itemsize
_LOW_BYTE = 0 if sys.byteorder == "little" else _LANE - 1


def compare(
    reference: Path,
    actual: Path,
    heatmap: Path,
    *,
    size: Tuple[int, int] = (360, 640),
    tolerance: int = 20,
    max_fraction: float = 0.04,
    max_mean: float = 5.0,
) -> Dict[str, Any]:
    """Compare two PNG screenshots, write ``heatmap`` and return the verdict.

    Both images are stretched to ``size`` (width, height). A pixel is changed
    when any channel differs by more than ``tolerance``. The check passes when
    the changed fraction and the mean absolute channel error (0..255) are both
    within their inclusive limits. The heatmap is written for every completed
    comparison. Raises ValueError for bad arguments or images, OSError for I/O.
    """
    width, height = _check_size(size)
    if type(tolerance) is not int or not 0 <= tolerance <= 255:
        raise ValueError("tolerance must be an integer from 0 to 255")
    max_fraction = _check_limit("max_fraction", max_fraction, 1)
    max_mean = _check_limit("max_mean", max_mean, 255)
    reference, actual, heatmap = _check_paths(reference, actual, heatmap)

    reference_size, expected = _load(reference, width, height)
    actual_size, observed = _load(actual, width, height)

    errors = bytes(map(abs, map(sub, expected, observed)))
    peaks = bytes(map(max, errors[0::3], errors[1::3], errors[2::3]))
    changed = len(peaks.translate(None, bytes(range(tolerance + 1))))
    changed_fraction = changed / len(peaks)
    mean_error = sum(errors) / len(errors)

    write_png(heatmap, width, height, _heatmap(expected, peaks, tolerance))
    return {
        "passed": changed_fraction <= max_fraction and mean_error <= max_mean,
        "changedFraction": changed_fraction,
        "meanError": mean_error,
        "size": [width, height],
        "referenceSize": reference_size,
        "actualSize": actual_size,
        "thresholds": {
            "tolerance": tolerance,
            "maxFraction": max_fraction,
            "maxMean": max_mean,
        },
    }


def _check_size(size: Sequence[int]) -> Sequence[int]:
    if (
        not isinstance(size, (tuple, list))
        or len(size) != 2
        or any(type(side) is not int or not 1 <= side <= MAX_SIDE for side in size)
    ):
        raise ValueError(f"size must be two integers from 1 to {MAX_SIDE}")
    return size


def _check_limit(name: str, value: float, upper: int) -> float:
    # The range test also rejects NaN and infinities.
    if type(value) not in (int, float) or not 0 <= value <= upper:
        raise ValueError(f"{name} must be a number from 0 to {upper}")
    return float(value)


def _check_paths(reference: Path, actual: Path, heatmap: Path) -> List[Path]:
    try:
        paths = [Path(path) for path in (reference, actual, heatmap)]
        resolved = [path.resolve() for path in paths]
    except (TypeError, RuntimeError) as error:  # wrong type, symlink loop
        raise ValueError(f"invalid path: {error}") from error
    for source, target in zip(paths[:2], resolved):
        if target == resolved[2] or _same_file(source, paths[2]):
            raise ValueError("heatmap must not overwrite an input image")
    return paths


def _same_file(first: Path, second: Path) -> bool:
    """Detect hard links and case-insensitive aliases of an existing file."""
    try:
        return os.path.samefile(first, second)
    except FileNotFoundError:
        return False


def _load(path: Path, width: int, height: int) -> Tuple[List[int], bytes]:
    """Read an image and return its original size and resampled RGB bytes."""
    source_width, source_height, rgb = read_png(path)
    if source_width * source_height > MAX_PIXELS:
        raise ValueError(f"image exceeds {MAX_PIXELS} pixels: {path}")
    return ([source_width, source_height], _resample(rgb, source_width, source_height, width, height))


def _spans(source: int, target: int) -> List[List[Tuple[int, int]]]:
    """For each target cell, list the (source index, overlap) pairs.

    Overlaps are exact integers: a source cell is ``target`` units long and a
    target cell is ``source`` units long, so each list's overlaps sum to
    ``source``.
    """
    spans = []
    for start in range(0, source * target, source):
        end = start + source
        spans.append(
            [
                (cell, min(end, (cell + 1) * target) - max(start, cell * target))
                for cell in range(start // target, (end - 1) // target + 1)
            ]
        )
    return spans


def _resample(rgb: bytes, source_width: int, source_height: int, width: int, height: int) -> bytes:
    """Resize by exact area averaging, rounding each channel once.

    Whole rows, then whole columns, are packed into big integers with one
    32-bit lane per channel, so the weighted sums run in C.
    """
    if (source_width, source_height) == (width, height):
        return rgb
    source_stride, stride = source_width * 3, width * 3
    area = source_width * source_height
    half = area // 2
    rows, columns = _spans(source_height, height), _spans(source_width, width)
    output = bytearray()
    for top in range(0, height, _STRIP_ROWS):
        strip_rows = rows[top : top + _STRIP_ROWS]
        sums = array("I")
        for span in strip_rows:
            total = 0
            for row, weight in span:
                lanes = bytearray(source_stride * _LANE)
                lanes[_LOW_BYTE::_LANE] = rgb[row * source_stride : (row + 1) * source_stride]
                total += int.from_bytes(lanes, sys.byteorder) * weight
            sums.frombytes(total.to_bytes(source_stride * _LANE, sys.byteorder))
        strip = bytearray(len(strip_rows) * stride)
        for x, span in enumerate(columns):
            for channel in range(3):
                total = sum(
                    int.from_bytes(sums[column * 3 + channel :: source_stride].tobytes(), sys.byteorder) * weight
                    for column, weight in span
                )
                values = array("I", total.to_bytes(len(strip_rows) * _LANE, sys.byteorder))
                strip[x * 3 + channel :: stride] = bytes([(value + half) // area for value in values])
        output += strip
    return bytes(output)


def _heatmap(rgb: bytes, peaks: bytes, tolerance: int) -> bytes:
    """Paint changes red (small) to yellow (large) over a dimmed grey image."""
    grey = bytes(
        [
            (299 * red + 587 * green + 114 * blue) // 2000
            for red, green, blue in zip(rgb[0::3], rgb[1::3], rgb[2::3])
        ]
    )
    span = max(1, 254 - tolerance)
    ramp = bytes(max(0, peak - tolerance - 1) * 255 // span for peak in range(256))
    # One big integer per plane merges all pixels in C; mask bytes are 0 or 255.
    mask = int.from_bytes(peaks.translate(bytes(255 * (peak > tolerance) for peak in range(256))), "little")
    shade = int.from_bytes(grey, "little")
    kept = shade & ~mask
    picture = bytearray(len(rgb))
    for channel, plane in enumerate((shade | mask, kept | int.from_bytes(peaks.translate(ramp), "little"), kept)):
        picture[channel::3] = plane.to_bytes(len(peaks), "little")
    return bytes(picture)
