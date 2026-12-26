"""Counts reconciliation: do the numbers on both sides of every handoff agree? Every figure carries its denominator and
as-of time; discrepancies are listed explicitly instead of being smoothed away."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from homereach.domain.readiness import STATE_SLA
from homereach.persistence.models import (
    Appointment,
    IdentityReview,
    InboundEvent,
    OutboxEvent,
    ReconciliationFinding,
    Referral,
)

UNRESOLVED_SLA = timedelta(days=2)  # matches the appointment `raise_exception` SLA in the transition matrix
# Working reading of "decide each pending review" in the daily reconciliation runbook. Not a legal deadline, and not reviewed.
IDENTITY_REVIEW_OVERDUE = timedelta(hours=24)
# Working reading of the daily look at quarantined inbound events. Not a legal deadline, and not reviewed.
QUARANTINE_OVERDUE = timedelta(hours=24)


def overdue_identity_reviews(session: Session, tenant_id: str, now: datetime) -> int:
    """Pending reviews older than the working daily step. A review that has been decided is not counted, however old it is."""
    return int(session.execute(select(func.count()).select_from(IdentityReview).where(
        IdentityReview.tenant_id == tenant_id, IdentityReview.status == "pending",
        IdentityReview.created_at < now - IDENTITY_REVIEW_OVERDUE)).scalar_one())


def referrals_past_sla(session: Session, tenant_id: str, now: datetime) -> int:
    """Referrals whose state has a timer and have reached it.

    The boundary matches the workspace summary field `stale_holds`: the moment the timer is reached counts. A state with no
    timer, including closed and completed, is not counted. The timers are the existing ones in `STATE_SLA`, not a new rule.
    """
    due = or_(*(and_(Referral.state == state, Referral.state_entered_at <= now - limit) for state, limit in STATE_SLA.items()))
    return int(session.execute(select(func.count()).select_from(Referral).where(
        Referral.tenant_id == tenant_id, due)).scalar_one())


def overdue_quarantined_events(session: Session, tenant_id: str, now: datetime) -> int:
    """Quarantined inbound events older than the working daily step.

    An event that was applied, superseded or a duplicate is not counted. One still inside the day is not counted: the source
    owner may still be looking. Nothing here retries the event or edits the stored row.
    """
    return int(session.execute(select(func.count()).select_from(InboundEvent).where(
        InboundEvent.tenant_id == tenant_id, InboundEvent.status == "quarantined",
        InboundEvent.received_at < now - QUARANTINE_OVERDUE)).scalar_one())


def _counts(session: Session, col, *where) -> dict[str, int]:
    rows = session.execute(select(col, func.count()).where(*where).group_by(col)).all()
    return {str(k): int(v) for k, v in rows}


def counts_report(session: Session, tenant_id: str, now: datetime) -> dict[str, Any]:
    inbound = _counts(session, InboundEvent.status, InboundEvent.tenant_id == tenant_id)
    applied_refs = {r for (r,) in session.execute(select(InboundEvent.source_ref).where(
        InboundEvent.tenant_id == tenant_id, InboundEvent.status == "applied",
        InboundEvent.event_type == "referral.created")).all()}
    local_refs = {r for (r,) in session.execute(select(Referral.source_ref).where(Referral.tenant_id == tenant_id)).all()}
    outbox = _counts(session, OutboxEvent.status, OutboxEvent.tenant_id == tenant_id)
    appts = _counts(session, Appointment.state, Appointment.tenant_id == tenant_id)
    unresolved = session.execute(select(Appointment).where(
        Appointment.tenant_id == tenant_id, Appointment.state == "unresolved")).scalars().all()
    held = session.execute(select(Appointment).where(
        Appointment.tenant_id == tenant_id, Appointment.awaiting_source_release).order_by(Appointment.start, Appointment.id)).scalars().all()
    asked = {str(p.get("appointment_id")): status for p, status in session.execute(select(OutboxEvent.payload, OutboxEvent.status).where(
        OutboxEvent.tenant_id == tenant_id, OutboxEvent.topic == "schedule.cancel_source")).all()} if held else {}
    findings = {a.id: session.execute(select(ReconciliationFinding.kind).where(ReconciliationFinding.appointment_id == a.id)
                                      .order_by(ReconciliationFinding.created_at.desc()).limit(1)).scalar()
                for a in (*unresolved, *held)}
    pending_identity = session.execute(select(func.count()).select_from(IdentityReview).where(
        IdentityReview.tenant_id == tenant_id, IdentityReview.status == "pending")).scalar() or 0
    return {
        "as_of": now.isoformat(),
        "inbound_events_by_status": inbound,
        "inbound_denominator": sum(inbound.values()),
        "referral_discrepancies": {
            "created_at_source_missing_locally": sorted(applied_refs - local_refs),
            "local_without_source_event": sorted(local_refs - applied_refs),
        },
        "outbox_by_status": outbox,
        "dead_letter_count": outbox.get("dead", 0),
        "appointments_by_state": appts,
        "unresolved": [
            {"appointment_id": a.id, "age_hours": round((now - a.updated_at).total_seconds() / 3600, 1),
             "sla_breached": now - a.updated_at > UNRESOLVED_SLA, "latest_finding": findings.get(a.id)}
            for a in unresolved
        ],
        "awaiting_source_release": [  # `needs_person`: the source refused or never answered, so someone has to cancel it there
            {"appointment_id": a.id, "start": a.start.isoformat(), "state": a.state, "needs_person": asked.get(a.id) != "pending",
             "latest_finding": findings.get(a.id)}
            for a in held
        ],
        "identity_reviews_pending": int(pending_identity),
        "note": "unresolved appointments hold capacity and are excluded from completed-care reporting",
    }
