"""Compare the monitor and both halves of the filmstrip on stock Cutleaf phone screens."""

from .errors import Failure, require
from .pngcodec import read_png


def _sample(path):
    try:
        width, height, rgb = read_png(path)
    except ValueError:
        raise Failure("INVALID_SCREEN", "Expected a complete native RGB or RGBA screenshot.", 1) from None
    require(200 <= width <= height, "portrait phone screenshot")
    # Coordinates in thousandths of the stock phone screens. Stay inside
    # the overlapping edits and away from the playhead, ticks and lime border.
    return (
        _region(width, height, rgb, range(335, 671, 7), range(180, 324, 3)),
        _region(width, height, rgb, range(180, 410, 5), range(565, 607, 2)),
        _region(width, height, rgb, range(656, 834, 5), range(565, 607, 2)),
    )


def _region(width, height, rgb, xs, ys):
    chroma, light = [], []
    for j in ys:
        y = j * height // 1000
        for i in xs:
            x = i * width // 1000
            offset = 3 * (y * width + x)
            pixel = rgb[offset : offset + 3]
            chroma.append(max(pixel) - min(pixel))
            light.append(sum(pixel) // 3)
    return round(sum(chroma) / len(chroma), 3), max(light) - min(light)


def analyze(directory):
    (color, before), *original = _sample(directory / "screen.png")
    (mono, after), *clips = _sample(directory / "timeline.png")
    # Dimmed clips are composited onto a blue-grey panel, adding up to
    # five levels of chroma on the emulators even for fully grey pixels.
    filmstrip = all(c >= 20 and m <= 8 and min(a, b) >= 32 for (c, a), (m, b) in zip(original, clips))
    return {
        "sourceChroma": color,
        "timelineChroma": mono,
        "sourceRange": before,
        "timelineRange": after,
        "clipChroma": [c for c, _ in clips],
        "filmstrip": filmstrip,
        "passed": color >= 20 and mono <= 5 and min(before, after) >= 32 and filmstrip,
    }
