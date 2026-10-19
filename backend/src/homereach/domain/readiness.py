"""Referral readiness with expiry (doc section 7, gap #12) and per-state SLA timers.

A referral is ready only if every required verification is current *through the visit*. Missing evidence
produces a hold or review task: an LLM or a prediction never fills the gap.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

REQUIRED_KINDS = ("order", "eligibility", "agreement", "supporting_data")
AUTHORIZATION_KIND = "authorization"


@dataclass(frozen=True)
class Verification:
    kind: str
    verified_at: datetime
    effective_from: datetime
    expires_at: datetime | None
    source_ref: str
    verified_by: str


@dataclass(frozen=True)
class ReadinessResult:
    ready: bool
    missing: tuple[str, ...] = ()
    expired: tuple[str, ...] = ()
    expires_before_visit: tuple[str, ...] = ()
    next_expiry: datetime | None = None
    actions: tuple[str, ...] = field(default=())


def evaluate_readiness(
    verifications: Iterable[Verification],
    now: datetime,
    visit_start: datetime | None = None,
    requires_authorization: bool = False,
) -> ReadinessResult:
    required = list(REQUIRED_KINDS) + ([AUTHORIZATION_KIND] if requires_authorization else [])
    horizon = visit_start or now
    latest: dict[str, Verification] = {}
    for v in sorted(verifications, key=lambda v: v.verified_at):
        latest[v.kind] = v

    missing, expired, before_visit = [], [], []
    expiries: list[datetime] = []
    for kind in required:
        v = latest.get(kind)
        if v is None or v.effective_from > now:
            missing.append(kind)
            continue
        if v.expires_at is not None:
            if v.expires_at <= now:
                expired.append(kind)
                continue
            expiries.append(v.expires_at)
            if v.expires_at <= horizon:
                before_visit.append(kind)

    ready = not (missing or expired or before_visit)
    actions: list[str] = []
    if missing:
        actions.append("create_hold_or_review_task_for_missing_evidence")
    if expired or before_visit:
        actions.append("return_to_validation_pending")
    return ReadinessResult(
        ready=ready,
        missing=tuple(missing),
        expired=tuple(expired),
        expires_before_visit=tuple(before_visit),
        next_expiry=min(expiries) if expiries else None,
        actions=tuple(actions),
    )


# SLA timers per state: stale holds surface in the queue instead of waiting silently.
STATE_SLA: dict[str, timedelta] = {
    "received": timedelta(hours=4),
    "validation_pending": timedelta(days=2),
    "needs_clinical_review": timedelta(days=1),
    "on_hold": timedelta(days=7),
    "ready": timedelta(days=5),
    "scheduled": timedelta(days=14),
}


@dataclass(frozen=True)
class SlaStatus:
    referral_id: str
    state: str
    age: timedelta
    breached: bool
    due_at: datetime


def sla_status(referral_id: str, state: str, entered_at: datetime, now: datetime) -> SlaStatus | None:
    limit = STATE_SLA.get(state)
    if limit is None:
        return None
    due = entered_at + limit
    return SlaStatus(referral_id, state, now - entered_at, now >= due, due)


def stale_queue(items: Iterable[tuple[str, str, datetime]], now: datetime) -> list[SlaStatus]:
    """Return breached items, oldest first, for the worklist 'stale' indicator."""
    out = [s for rid, st, ts in items if (s := sla_status(rid, st, ts, now)) and s.breached]
    return sorted(out, key=lambda s: s.due_at)


def queue_order(rows: Iterable[dict]) -> list[dict]:
    """Queue = assigned service priority first, then waiting age. NEVER a model score (doc section 6)."""
    return sorted(rows, key=lambda r: (r["service_priority"], r["received_at"]))
