"""Generate standalone elapsed-time playback functions from a sampled motion curve."""

import math

from .errors import require

_SWIFT = """public enum SimHarborMotion {
    public static let durationMs: Double = %s
    private static let samples: [Double] = [
%s
    ]

    public static func progress(_ elapsedMs: Double) -> Double {
        guard elapsedMs > 0 else { return 0 }
        guard elapsedMs < durationMs else { return 1 }
        let x = elapsedMs / durationMs * Double(samples.count - 1)
        let i = min(Int(x), samples.count - 2)
        return samples[i] + (samples[i + 1] - samples[i]) * (x - Double(i))
    }

    public static func value(_ elapsedMs: Double, _ from: Double, _ to: Double) -> Double {
        let p = progress(elapsedMs)
        return from * (1 - p) + to * p
    }
}
"""

_KOTLIN = """object SimHarborMotion {
    const val durationMs: Double = %s
    private val samples = doubleArrayOf(
%s
    )

    fun progress(elapsedMs: Double): Double {
        if (!(elapsedMs > 0.0)) return 0.0
        if (elapsedMs >= durationMs) return 1.0
        val x = elapsedMs / durationMs * (samples.size - 1)
        val i = minOf(x.toInt(), samples.size - 2)
        return samples[i] + (samples[i + 1] - samples[i]) * (x - i)
    }

    fun value(elapsedMs: Double, from: Double, to: Double): Double {
        val p = progress(elapsedMs)
        return from * (1.0 - p) + to * p
    }
}
"""

_TYPESCRIPT = """export class SimHarborMotion {
    static readonly durationMs: number = %s;
    private static readonly samples: number[] = [
%s
    ];

    static progress(elapsedMs: number): number {
        if (!(elapsedMs > 0)) return 0;
        if (elapsedMs >= SimHarborMotion.durationMs) return 1;
        const samples: number[] = SimHarborMotion.samples;
        const x: number = elapsedMs / SimHarborMotion.durationMs * (samples.length - 1);
        const i: number = Math.min(Math.floor(x), samples.length - 2);
        return samples[i] + (samples[i + 1] - samples[i]) * (x - i);
    }

    static value(elapsedMs: number, from: number, to: number): number {
        const p: number = SimHarborMotion.progress(elapsedMs);
        return from * (1 - p) + to * p;
    }
}
"""


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high and math.isfinite(value)


def sources(playback):
    """Return three source files as text. Only built-in numeric values enter the templates."""
    require(
        type(playback) is dict
        and set(playback) == {"format", "durationMs", "progress"}
        and type(playback["format"]) is str
        and playback["format"] == "simharbor-playback/v1",
        "playback format",
    )
    duration = playback["durationMs"]
    points = playback["progress"]
    require(_number(duration, 50, 5000), "playback duration")
    require(
        type(points) is list
        and 2 <= len(points) <= 601
        and all(_number(point, -1, 2) for point in points)
        and points[0] == 0
        and points[-1] == 1,
        "playback progress",
    )
    # Float repr round-trips to Double and keeps a decimal point for Kotlin integer-valued samples.
    literals = [repr(float(point)) for point in points]
    rows = ",\n".join("        " + ", ".join(literals[i : i + 6]) for i in range(0, len(literals), 6))
    return {
        "SimHarborMotion." + ext: template % (repr(float(duration)), rows)
        for ext, template in (("swift", _SWIFT), ("kt", _KOTLIN), ("ts", _TYPESCRIPT))
    }
