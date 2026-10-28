"""Randomized-holdout helpers: power calculation, deterministic salted assignment, sample-ratio-mismatch check and arm rules.

The holdout arm receives usual care only: no study intervention and no displayed score. Assignment is a pure function of
(salt, unit) so it cannot be influenced by who asks, and it is recorded once and never changed."""

from __future__ import annotations

import hashlib
import math
from statistics import NormalDist
from typing import Any

from homereach.domain.errors import DomainError, ProblemCode

HOLDOUT = "holdout"


def ethics_determination() -> dict:
    """H6.1 is open. A string stored on an experiment is not this determination."""
    return {"decided": False, "kind": None}


def production_start_problem() -> str:
    return ("production does not start an experiment. No ethics determination is recorded, "
            "and this service cannot record one (H6.1).")
INTERVENTIONS = ("reminder_call", "transport_help", "extra_outreach_attempt", "schedule_flexibility_offer")
# Consent, quiet hours and contact suppression (domain.outreach) still apply to every intervention; this vocabulary only
# bounds what a study may log.
BUCKETS = 10_000


def required_per_arm(baseline_rate: float, min_detectable_effect: float, alpha: float = 0.05, power: float = 0.80) -> int:
    """Two-sided, two-proportion normal approximation. `min_detectable_effect` is the absolute change in the rate
    (e.g. 0.05 = five percentage points). Returns the sample size PER ARM."""
    if not 0 < baseline_rate < 1:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "baseline_rate must be between 0 and 1")
    p2 = baseline_rate + min_detectable_effect
    if min_detectable_effect == 0 or not 0 < p2 < 1:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "min_detectable_effect must be non-zero and keep the rate inside (0, 1)")
    if not (0 < alpha < 0.5 and 0.5 <= power < 1):
        raise DomainError(ProblemCode.VALIDATION_ERROR, "alpha must be in (0, 0.5) and power in [0.5, 1)")
    nd = NormalDist()
    za, zb = nd.inv_cdf(1 - alpha / 2), nd.inv_cdf(power)
    pbar = (baseline_rate + p2) / 2
    num = (za * math.sqrt(2 * pbar * (1 - pbar)) + zb * math.sqrt(baseline_rate * (1 - baseline_rate) + p2 * (1 - p2))) ** 2
    return math.ceil(num / (p2 - baseline_rate) ** 2)


def validate_arms(arms: list[dict[str, Any]], holdout_fraction: float) -> list[dict[str, Any]]:
    if not 0.05 <= holdout_fraction <= 0.5:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "holdout_fraction must be between 0.05 and 0.5")
    keys = [a.get("key") for a in arms]
    if len(set(keys)) != len(keys) or HOLDOUT not in keys or len(arms) < 2:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "arms need unique keys, a 'holdout' arm and at least one other arm")
    out = []
    for a in arms:
        interventions = list(a.get("interventions", []))
        bad = [i for i in interventions if i not in INTERVENTIONS]
        if bad:
            raise DomainError(ProblemCode.VALIDATION_ERROR, "unknown intervention", {"unknown": bad})
        if a["key"] == HOLDOUT and (interventions or a.get("score_visible")):
            raise DomainError(ProblemCode.VALIDATION_ERROR, "the holdout arm gets usual care only: no interventions, no score display")
        if a["key"] != HOLDOUT and not interventions:
            raise DomainError(ProblemCode.VALIDATION_ERROR, f"arm '{a['key']}' must define at least one intervention")
        out.append({"key": str(a["key"]), "label": str(a.get("label", a["key"]))[:80], "interventions": interventions,
                    "score_visible": bool(a.get("score_visible", False))})
    return out


def bucket(salt: str, unit_id: str) -> int:
    return int(hashlib.sha256(f"{salt}:{unit_id}".encode()).hexdigest()[:12], 16) % BUCKETS


def assign_arm(salt: str, unit_id: str, arms: list[dict[str, Any]], holdout_fraction: float) -> tuple[str, int]:
    """Holdout takes the low bucket range; remaining buckets are split evenly across the non-holdout arms."""
    b = bucket(salt, unit_id)
    cut = int(holdout_fraction * BUCKETS)
    if b < cut:
        return HOLDOUT, b
    others = [a["key"] for a in arms if a["key"] != HOLDOUT]
    width = (BUCKETS - cut) / len(others)
    return others[min(len(others) - 1, int((b - cut) / width))], b


def sample_ratio_check(counts: dict[str, int], arms: list[dict[str, Any]], holdout_fraction: float) -> dict[str, Any]:
    """Chi-square goodness-of-fit of observed assignment counts against the design. A small p flags broken randomization."""
    n = sum(counts.values())
    others = [a["key"] for a in arms if a["key"] != HOLDOUT]
    expected = {HOLDOUT: n * holdout_fraction, **{k: n * (1 - holdout_fraction) / len(others) for k in others}}
    if n < 50:
        return {"status": "insufficient_data", "n": n}
    chi2 = sum((counts.get(k, 0) - e) ** 2 / e for k, e in expected.items() if e > 0)
    df = len(expected) - 1
    p = _chi2_sf(chi2, df)
    return {"status": "mismatch" if p < 0.001 else "ok", "n": n, "chi2": round(chi2, 3), "df": df, "p_value": round(p, 5),
            "expected": {k: round(v, 1) for k, v in expected.items()}}


def _chi2_sf(x: float, df: int) -> float:
    """Survival function via the regularized upper incomplete gamma (series/continued fraction); no scipy dependency."""
    a, xx = df / 2.0, x / 2.0
    if xx <= 0:
        return 1.0
    if xx < a + 1:
        term = total = 1.0 / a
        n = a
        for _ in range(500):
            n += 1
            term *= xx / n
            total += term
            if abs(term) < abs(total) * 1e-12:
                break
        return max(0.0, 1.0 - total * math.exp(-xx + a * math.log(xx) - math.lgamma(a)))
    b, c, d = xx + 1 - a, 1e300, 1 / (xx + 1 - a)
    h = d
    for i in range(1, 500):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = 1e-300 if abs(d) < 1e-300 else d
        c = b + an / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1 / d
        delta = d * c
        h *= delta
        if abs(delta - 1) < 1e-12:
            break
    return min(1.0, math.exp(-xx + a * math.log(xx) - math.lgamma(a)) * h)
