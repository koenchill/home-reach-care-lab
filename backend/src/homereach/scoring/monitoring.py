"""Model monitoring primitives: population stability index (PSI), per-feature and score drift between two windows, and
shadow-vs-current comparison. Thresholds follow the conventional PSI bands and are recommendations only: a breach never
changes serving automatically; pausing display is a named human decision. Too little data yields `insufficient_data`,
never a reassuring `ok`."""

from __future__ import annotations

import math
from collections.abc import Sequence

PSI_WATCH = 0.10
PSI_ACTION = 0.25
MIN_WINDOW = 200
EPS = 1e-4


def psi(expected: Sequence[float], actual: Sequence[float], bins: int = 10) -> float:
    """PSI with quantile bins taken from the baseline. Discrete features with few distinct values collapse to those values."""
    if not expected or not actual:
        raise ValueError("both windows must be non-empty")
    base = sorted(expected)
    edges: list[float] = []
    for i in range(1, bins):
        e = base[min(len(base) - 1, int(i * len(base) / bins))]
        if not edges or e > edges[-1]:
            edges.append(e)

    def dist(xs: Sequence[float]) -> list[float]:
        counts = [0] * (len(edges) + 1)
        for x in xs:
            k = 0
            while k < len(edges) and x >= edges[k]:
                k += 1
            counts[k] += 1
        n = len(xs)
        return [max(c / n, EPS) for c in counts]

    e, a = dist(expected), dist(actual)
    return sum((ai - ei) * math.log(ai / ei) for ei, ai in zip(e, a, strict=True))


def level(value: float) -> str:
    return "action" if value >= PSI_ACTION else "watch" if value >= PSI_WATCH else "stable"


def drift_report(baseline: list[dict], recent: list[dict], features: Sequence[str], min_window: int = MIN_WINDOW) -> dict:
    """Each row: {"features": {...}, "probability": float}. Returns PSI per feature and for the score, plus an overall level."""
    if len(baseline) < min_window or len(recent) < min_window:
        return {"status": "insufficient_data", "min_window": min_window, "baseline_n": len(baseline), "recent_n": len(recent),
                "features": {}, "score": None, "overall": "unknown",
                "note": "drift cannot be assessed; this is not a clean bill of health"}
    out: dict[str, dict] = {}
    for f in features:
        v = psi([r["features"][f] for r in baseline], [r["features"][f] for r in recent])
        out[f] = {"psi": round(v, 4), "level": level(v)}
    sv = psi([r["probability"] for r in baseline], [r["probability"] for r in recent])
    score = {"psi": round(sv, 4), "level": level(sv)}
    worst = max((x["level"] for x in [*out.values(), score]), key=("stable", "watch", "action").index)
    return {"status": "assessed", "min_window": min_window, "baseline_n": len(baseline), "recent_n": len(recent),
            "features": out, "score": score, "overall": worst,
            "recommendation": {"stable": "none", "watch": "review within one week",
                               "action": "a named owner decides whether to pause score display (never automatic)"}[worst]}


def shadow_comparison(current: Sequence[float], shadow: Sequence[float]) -> dict:
    """Paired scores from the serving model and a candidate model on the same bookings."""
    if len(current) != len(shadow) or not current:
        raise ValueError("paired, non-empty score lists required")
    n = len(current)
    mad = sum(abs(a - b) for a, b in zip(current, shadow, strict=True)) / n
    ra, rb = _ranks(current), _ranks(shadow)
    ma, mb = sum(ra) / n, sum(rb) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb, strict=True))
    va, vb = sum((x - ma) ** 2 for x in ra), sum((y - mb) ** 2 for y in rb)
    rho = cov / math.sqrt(va * vb) if va > 0 and vb > 0 else None
    return {"n": n, "mean_abs_difference": round(mad, 6), "rank_correlation": None if rho is None else round(rho, 4)}


def _ranks(xs: Sequence[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks
