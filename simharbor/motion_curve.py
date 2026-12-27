"""Fit reusable timing functions to measured progress using only the standard library."""

import math

from .errors import require

FAMILIES = (
    "linear",
    "cosine",
    "smoothstep",
    "ease-in",
    "ease-out",
    "exponential",
    "cubic-bezier",
    "spring",
    "viscous",
    "pulse-response",
)


def _cubic(t, p, q):
    s = 1 - t
    return t * (3 * s * (p * s + q * t) + t * t)


def _bezier(x, x1, y1, x2, y2):
    # The parameter of the cubic is not elapsed time. Invert the horizontal
    # projection with safeguarded Newton steps, including flat endpoints.
    lo, hi, t = 0.0, 1.0, x
    for _ in range(20):
        error = _cubic(t, x1, x2) - x
        if abs(error) < 1e-9:
            break
        if error > 0:
            hi = t
        else:
            lo = t
        slope = 3 * ((1 - t) ** 2 * x1 + 2 * t * (1 - t) * (x2 - x1) + t * t * (1 - x2))
        candidate = t - error / slope if slope > 1e-8 else lo
        t = candidate if lo < candidate < hi else (lo + hi) / 2
    return _cubic(t, y1, y2)


def _step(t, omega, damping):
    """Unit step from rest, unit mass. omega is radians per observed duration."""
    x = t * omega
    if abs(damping - 1) < 1e-7:
        return 1 - (1 + x) * math.exp(-x)
    if damping < 1:
        q = math.sqrt(1 - damping**2)
        return 1 - math.exp(-damping * x) * (math.cos(q * x) + damping / q * math.sin(q * x))
    q = math.sqrt(damping**2 - 1)
    a, b = damping - q, damping + q
    return 1 - (b * math.exp(-a * x) - a * math.exp(-b * x)) / (2 * q)


def _viscous(t, decay, drive):
    """Finite constant drive followed by coasting under linear drag."""
    u = min(t, drive)
    return u + math.expm1(-decay * u) * math.exp(-decay * (t - u)) / decay


def value(family, params, t):
    if t <= 0 or t >= 1:
        return 0.0 if t <= 0 else 1.0
    if family == "linear":
        return t
    if family == "smoothstep":
        return t * t * (3 - 2 * t)
    if family == "cosine":
        return (1 - math.cos(math.pi * t)) / 2
    if family == "ease-in":
        return t ** params["power"]
    if family == "ease-out":
        return 1 - (1 - t) ** params["power"]
    if family == "exponential":
        k = params["decay"]
        return math.expm1(-k * t) / math.expm1(-k)
    if family in ("viscous", "pulse-response"):
        k = params["decay"]
        # In the one-parameter family the drive lasts for one time constant.
        # A second parameter is useful only when the data can resolve it.
        d = 1 / k if family == "viscous" else params["drive"]
        return _viscous(t, k, d) / _viscous(1, k, d)
    if family == "cubic-bezier":
        return _bezier(t, params["x1"], params["y1"], params["x2"], params["y2"])
    if family == "spring":
        w, z = params["omega"], params["dampingRatio"]
        return _step(t, w, z) / _step(1, w, z)
    raise ValueError("Unsupported motion model")


# Bounded multi-start fits. Exclude negative time, divergent springs and
# backwards-running Bezier clocks. Vertical overshoot is intentionally allowed.
_SEARCH = {
    "ease-in": ({"power": (1.01, 10)}, [[2]]),
    "ease-out": ({"power": (1.01, 10)}, [[2]]),
    "exponential": ({"decay": (0.01, 16)}, [[3]]),
    "viscous": ({"decay": (1, 32)}, [[6]]),
    "pulse-response": ({"decay": (0.05, 32), "drive": (0.01, 1)}, [[4, 0.3], [9, 0.1], [16, 0.6]]),
    "cubic-bezier": (
        {"x1": (0, 1), "y1": (-1, 2), "x2": (0, 1), "y2": (-1, 2)},
        [[0.42, 0, 0.58, 1], [0.22, 0.1, 0.25, 1], [0.15, 0.7, 0.4, 1.2]],
    ),
    "spring": (
        {"omega": (0.5, 40), "dampingRatio": (0.08, 3)},
        [[5, 1], [8, 0.75], [12, 0.45], [18, 0.32], [25, 0.2], [34, 0.12]],
    ),
}


def _minimize(loss, bounds, seed):
    """Small bounded Nelder–Mead simplex. Only the training split reaches loss()."""
    n = len(seed)

    def score(point):
        p = tuple(min(high, max(low, x)) for x, (low, high) in zip(point, bounds))
        return loss(p), p

    simplex = [score(seed)]
    for i, (low, high) in enumerate(bounds):
        p = seed.copy()
        p[i] += (high - low) * (0.04 if p[i] < high else -0.04)
        simplex.append(score(p))
    for _ in range(170):
        simplex.sort()
        if simplex[-1][0] - simplex[0][0] < 1e-14:
            break
        center = [sum(p[i] for _, p in simplex[:-1]) / n for i in range(n)]
        worst = simplex[-1][1]

        def move(scale, center=center, worst=worst):
            return score([a + scale * (a - b) for a, b in zip(center, worst)])

        reflected = move(1)
        if reflected < simplex[0]:
            simplex[-1] = min(reflected, move(2))
        elif reflected < simplex[-2]:
            simplex[-1] = reflected
        else:
            contracted = move(0.5 if reflected < simplex[-1] else -0.5)
            if contracted < min(reflected, simplex[-1]):
                simplex[-1] = contracted
            else:
                best = simplex[0][1]
                for j in range(1, n + 1):
                    simplex[j] = score([(a + b) / 2 for a, b in zip(best, simplex[j][1])])
    return min(simplex)


def _parameters(family, train):
    if family not in _SEARCH:
        return {}
    bounds, seeds = _SEARCH[family]
    # Cap work on high-refresh displays. Evaluation below still visits every point.
    points = train[:: max(1, math.ceil(len(train) / 128))]

    def loss(p):
        params = dict(zip(bounds, p))
        return sum((value(family, params, t) - y) ** 2 for t, y in points) / len(points)

    _, best = min(_minimize(loss, list(bounds.values()), seed) for seed in seeds)
    return dict(zip(bounds, (round(x, 9) for x in best)))


def residuals(pairs):
    """Pairs contain elapsed time and signed error, before any rounding."""
    at, peak = max(pairs, key=lambda xy: abs(xy[1]))
    return {
        "count": len(pairs),
        "rmse": math.sqrt(sum(e * e for _, e in pairs) / len(pairs)),
        "meanAbs": sum(abs(e) for _, e in pairs) / len(pairs),
        "maxAbs": abs(peak),
        "peakAt": at,
    }


def _cross_validation(family, train):
    """Interleaved inner folds test prediction on sparse accelerations. Never see the outer holdout."""
    predictions = []
    for fold in range(3):
        indices = set(range(1 + fold, len(train) - 1, 3))
        params = _parameters(family, [row for i, row in enumerate(train) if i not in indices])
        for i in sorted(indices):
            t, y = train[i]
            predictions.append((t, value(family, params, t) - y))
    return residuals(predictions)


def fit(points, family="auto"):
    """Fit normalized, signed-to-positive travel. Keep endpoints for normalization."""
    require(family in ("auto", *FAMILIES), "motion function")
    require(len(points) >= 9, "at least nine moving samples")
    held = set(range(2, len(points) - 1, 4))
    train = [xy for i, xy in enumerate(points) if i not in held]
    test = [points[i] for i in sorted(held)]
    candidates = []
    for name in FAMILIES:
        params = _parameters(name, train)

        def metrics(rows, name=name, params=params):
            return residuals([(t, value(name, params, t) - v) for t, v in rows])

        training = metrics(train)
        validation = _cross_validation(name, train)
        # Penalize additional fitted parameters. The outer holdout never affects selection.
        score = math.log(max(1e-12, validation["rmse"] ** 2)) + len(params) * math.log(len(train)) / len(train)
        candidates.append(
            {
                "family": name,
                "parameters": params,
                "training": training,
                "crossValidation": validation,
                "score": score,
                "holdout": metrics(test),
            }
        )
    candidates.sort(key=lambda item: item["score"])
    selected = next(item for item in candidates if family in ("auto", item["family"]))
    return {"selected": selected, "heldIndices": sorted(held), "candidates": candidates}


def render(model, count):
    require(type(count) is int and 2 <= count <= 601, "playback resolution")
    return [round(value(model["family"], model["parameters"], i / (count - 1)), 8) for i in range(count)]
