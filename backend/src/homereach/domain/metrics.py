"""Executable metric definitions (docs/metrics.md, doc section 1). Every result names its denominator and window."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class ReferralFact:
    referral_id: str
    eligible_at: datetime
    withdrawn: bool = False
    completed_at: datetime | None = None
    subgroup: str | None = None
    touches: int = 0


@dataclass(frozen=True)
class Conversion:
    numerator: int
    denominator: int
    rate: float | None
    censored: int
    horizon_days: int


def _matured(f: ReferralFact, horizon: timedelta, now: datetime) -> bool:
    return f.eligible_at + horizon <= now


def conversion(facts: Iterable[ReferralFact], horizon_days: int, now: datetime) -> Conversion:
    """Referral-to-visit conversion: completed-within-horizon / eligible, non-withdrawn, horizon-matured referrals.
    Not-yet-matured referrals are censored and reported separately (never counted as failures)."""
    horizon = timedelta(days=horizon_days)
    num = den = cens = 0
    for f in facts:
        if f.withdrawn:
            continue
        if not _matured(f, horizon, now):
            cens += 1  # horizon still open: excluded from both sides to avoid biasing the rate
            continue
        done_in_horizon = f.completed_at is not None and f.completed_at - f.eligible_at <= horizon
        den += 1
        num += 1 if done_in_horizon else 0
    return Conversion(num, den, (num / den) if den else None, cens, horizon_days)


def _nearest_rank(sorted_vals: Sequence[float], p: float) -> float:
    k = max(1, math.ceil(p * len(sorted_vals)))
    return sorted_vals[k - 1]


@dataclass(frozen=True)
class TimeToVisit:
    n_completed: int
    median_days: float | None
    p90_days: float | None
    censored: int


def time_to_first_visit(facts: Iterable[ReferralFact], horizon_days: int, now: datetime) -> TimeToVisit:
    horizon = timedelta(days=horizon_days)
    days: list[float] = []
    cens = 0
    for f in facts:
        if f.withdrawn:
            continue
        if f.completed_at is not None:
            days.append((f.completed_at - f.eligible_at).total_seconds() / 86400)
        elif not _matured(f, horizon, now):
            cens += 1
    days.sort()
    if not days:
        return TimeToVisit(0, None, None, cens)
    return TimeToVisit(len(days), _nearest_rank(days, 0.5), _nearest_rank(days, 0.9), cens)


@dataclass(frozen=True)
class SubgroupGap:
    subgroup: str
    n: int
    rate: float | None
    gap_vs_overall: float | None
    suppressed: bool


def equity_gap(facts: Sequence[ReferralFact], horizon_days: int, now: datetime, min_n: int = 30) -> list[SubgroupGap]:
    overall = conversion(facts, horizon_days, now)
    groups: dict[str, list[ReferralFact]] = {}
    for f in facts:
        if f.subgroup is not None:
            groups.setdefault(f.subgroup, []).append(f)
    out = []
    for name, rows in sorted(groups.items()):
        c = conversion(rows, horizon_days, now)
        if c.denominator < min_n or overall.rate is None or c.rate is None:
            out.append(SubgroupGap(name, c.denominator, None, None, True))
        else:
            out.append(SubgroupGap(name, c.denominator, c.rate, c.rate - overall.rate, False))
    return out


def coordinator_effort(total_touches: int, completed_visits: int) -> float | None:
    """Touches per completed visit (monthly). None when no visits completed (undefined, not zero)."""
    return (total_touches / completed_visits) if completed_visits else None


# ---- label definition (appendix gap #3) -------------------------------------------------------
PATIENT_SIDE = {"cancelled_patient", "no_show"}
OPERATIONAL = {"cancelled_operational", "cancelled_provider", "service_incomplete"}


def booking_label(final_state: str | None, window_closed: bool, label_mature: bool) -> int | None:
    """1 = patient-side noncompletion in window; 0 = completed; None = unknown or operational (excluded from patient label).
    Unavailable/immature labels are unknown, never negative. Provider cancellations never count as positive."""
    if final_state is None or not window_closed or not label_mature:
        return None
    if final_state in PATIENT_SIDE:
        return 1
    if final_state == "completed":
        return 0
    return None
