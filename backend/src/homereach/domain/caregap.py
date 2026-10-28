"""Care-gap measure rules (gap #25: claims, utilization and quality signals were unused).

A measure turns documented events into an open/closed/overdue worklist with an explicit denominator. Rules are data, so a clinical
owner can review them. Two properties are enforced in code, not by convention:

* a gap is closed ONLY by a documented event; a model score can neither close, open nor exclude a gap;
* censoring is explicit: a gap whose window has not elapsed is `open`, never counted as a failure in the rate.

The two bundled measures are OPERATIONAL demonstrations on synthetic event kinds. Real quality measures (HEDIS-style or
payer-specific) need a named clinical owner and licensed specifications before use: status stays `draft_needs_owner`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .errors import DomainError, ProblemCode

FORBIDDEN_EVIDENCE = frozenset({"model_score", "score", "prediction", "risk_score"})


@dataclass(frozen=True)
class Event:
    kind: str
    at: datetime


@dataclass(frozen=True)
class PatientFacts:
    patient_ref: str
    trigger_at: datetime
    events: tuple[Event, ...] = ()
    exclusion_kinds: frozenset[str] = frozenset()  # documented reasons (e.g. hospice, withdrawn), never a score


@dataclass(frozen=True)
class Measure:
    key: str
    title: str
    trigger_kind: str
    closing_kinds: frozenset[str]
    window_days: int
    exclusion_kinds: frozenset[str]
    owner_role: str
    status: str = "draft_needs_owner"

    def __post_init__(self) -> None:
        bad = (self.closing_kinds | self.exclusion_kinds) & FORBIDDEN_EVIDENCE
        if bad:
            raise DomainError(ProblemCode.VALIDATION_ERROR, "a care gap can only be closed or excluded by a documented event, never a score",
                              {"kinds": sorted(bad)})
        if not self.closing_kinds or self.window_days <= 0:
            raise DomainError(ProblemCode.VALIDATION_ERROR, "a measure needs closing events and a positive window")


@dataclass(frozen=True)
class GapResult:
    patient_ref: str
    status: str  # closed | closed_late | open | overdue | excluded
    due_at: datetime
    closed_at: datetime | None = None


@dataclass(frozen=True)
class MeasureSummary:
    measure: str
    denominator: int
    numerator: int
    rate: float | None
    open: int
    overdue: int
    excluded: int
    closed_late: int
    note: str


MEASURES: dict[str, Measure] = {
    m.key: m
    for m in (
        Measure("post_acute_visit_7d", "First visit within 7 days of a post-acute referral", "post_acute_referral_received",
                frozenset({"visit_completed"}), 7, frozenset({"hospice_enrolled", "patient_withdrew", "deceased"}), "operations_leader"),
        Measure("missed_visit_followup_7d", "Follow-up within 7 days of a missed visit", "visit_missed",
                frozenset({"visit_completed", "visit_booked", "closure_documented"}), 7,
                frozenset({"hospice_enrolled", "patient_withdrew", "deceased"}), "clinical_reviewer"),
    )
}


def evaluate_patient(m: Measure, f: PatientFacts, now: datetime) -> GapResult:
    due = f.trigger_at + timedelta(days=m.window_days)
    if f.exclusion_kinds & m.exclusion_kinds:
        return GapResult(f.patient_ref, "excluded", due)
    closers = sorted((e for e in f.events if e.kind in m.closing_kinds and e.at >= f.trigger_at), key=lambda e: e.at)
    if closers:
        first = closers[0]
        return GapResult(f.patient_ref, "closed" if first.at <= due else "closed_late", due, first.at)
    return GapResult(f.patient_ref, "open" if now <= due else "overdue", due)


def evaluate(m: Measure, facts: list[PatientFacts], now: datetime) -> tuple[list[GapResult], MeasureSummary]:
    results = [evaluate_patient(m, f, now) for f in facts]
    excluded = sum(r.status == "excluded" for r in results)
    closed = sum(r.status == "closed" for r in results)
    late = sum(r.status == "closed_late" for r in results)
    overdue = sum(r.status == "overdue" for r in results)
    open_ = sum(r.status == "open" for r in results)
    # denominator: non-excluded patients whose window has elapsed or who already closed in time (not-yet-due gaps are censored)
    den = closed + late + overdue
    rate = (closed / den) if den else None
    return results, MeasureSummary(
        m.key, den, closed, None if rate is None else round(rate, 4), open_, overdue, excluded, late,
        "rate = closed within window / (closed + closed late + overdue); open gaps inside their window are censored and excluded patients removed")


def owners_assigned() -> bool:
    """A measure with status draft_needs_owner has no named owner. None of the bundled measures does."""
    return bool(MEASURES) and all(m.status != "draft_needs_owner" for m in MEASURES.values())
