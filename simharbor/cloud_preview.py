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
    chroma, light, balance = [], [], []
    for j in ys:
        y = j * height // 1000
        for i in xs:
            x = i * width // 1000
            offset = 3 * (y * width + x)
            pixel = rgb[offset : offset + 3]
            chroma.append(max(pixel) - min(pixel))
            light.append(sum(pixel) // 3)
            balance.append(pixel[0] - pixel[2])
    return round(sum(chroma) / len(chroma), 3), max(light) - min(light), round(sum(balance) / len(balance), 3)


def analyze(directory, *, mono=True):
    (color, before, cool), *original = _sample(directory / "screen.png")
    (graded, after, warm), *clips = _sample(directory / "timeline.png")
    # Dimmed clips are composited onto a blue-grey panel, adding up to
    # five levels of chroma on the emulators even for fully grey pixels.
    # An unfiltered Coast frame is colorful too. Amber must warm the
    # monitor. A dimmed thumbnail can already contain the red lighthouse,
    # so allow a substantial loss of chroma instead of a second red shift.
    monitor = graded <= 5 if mono else graded >= 8 and warm >= 8 and warm - cool >= 12
    filmstrip = all(
        c >= 20 and min(a, b) >= 32 and (m <= 8 if mono else m >= 8 and y >= 8 and (y - x >= 8 or c - m >= 12))
        for (c, a, x), (m, b, y) in zip(original, clips)
    )
    balance = (
        {}
        if mono
        else {
            "sourceRedBlue": [cool, *(p[2] for p in original)],
            "timelineRedBlue": [warm, *(p[2] for p in clips)],
        }
    )
    return {
        "sourceChroma": color,
        "timelineChroma": graded,
        "sourceRange": before,
        "timelineRange": after,
        "clipChroma": [p[0] for p in clips],
        **balance,
        "filmstrip": filmstrip,
        "passed": color >= 20 and monitor and min(before, after) >= 32 and filmstrip,
    }
