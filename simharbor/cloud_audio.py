"""Compare the surf in the Cutleaf 2× export with the first 7.5 seconds of Coast."""

import array
import math
import sys
from pathlib import Path

from . import media_check
from .errors import Failure

RATE = 16000
STEP_MS = 10
MARGIN = 300 // STEP_MS
SILENCE = 32768 * 10 ** (-58 / 20)  # -58 dBFS peak in signed 16-bit PCM


def _pcm(path, seconds):
    data = media_check.decode(
        path, "-map", "0:a:0", "-vn", "-t", str(seconds), "-ac", "1", "-ar", str(RATE), "-f", "s16le"
    )
    samples = array.array("h", data)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def _envelope(samples, step):
    # Differencing emphasizes the repeating surf swells over low wind rumble.
    # Their intensity tracks the edit even when a renderer preserves pitch.
    result = []
    for start in range(0, len(samples) - step + 1, step):
        block = samples[start : start + step]
        result.append(math.sqrt(sum((a - b) ** 2 for a, b in zip(block, block[1:])) / (step - 1)))
    return result


def _silence(samples):
    leading = longest = run = 0
    for i, amplitude in enumerate(samples, 1):
        if abs(amplitude) < SILENCE:
            run += 1
            if run == i:
                leading = run
            longest = max(longest, run)
        else:
            run = 0
    return round(leading * 1000 / RATE), round(longest * 1000 / RATE)


def analyze(movie: Path, source: Path) -> dict:
    """Estimate surf delay in 10 ms steps within ±300 ms. Positive means the export lags."""
    step = RATE * STEP_MS // 1000
    expected = _envelope(_pcm(source, 7.5), step * 2)
    samples = _pcm(movie, 3.75)
    actual = _envelope(samples, step)
    end = min(len(expected), len(actual)) - MARGIN
    if end <= MARGIN:
        raise Failure("SHORT_AUDIO", "Insufficient audio to compare Cutleaf exports.", 1)

    # Use the same source windows for every offset. Prefer zero on flat or tied scores.
    reference = expected[MARGIN:end]
    score, _, lag = max(
        (media_check.correlation(reference, actual[MARGIN + i : end + i]), -abs(i), i)
        for i in range(-MARGIN, MARGIN + 1)
    )
    leading, longest = _silence(samples)
    return {
        "audioLagMs": lag * STEP_MS,
        "envelopeCorrelation": score,
        "leadingSilenceMs": leading,
        "longestSilenceMs": longest,
    }
