"""Durable lone-worker alerts: a clinician checked in and no check-out arrived by planned end plus grace.

The rules (grace, acknowledgement and escalation clocks, immutable outcome) are `domain.safety`; this module keeps the result so it
survives a restart and can be acknowledged and closed by a named person, and counts what is overdue for the metrics.

What this does and does not do (`docs/runbooks/lone-worker.md`):
- It creates the record and shows who should be responding now. It does not call, message or page anyone: delivery needs a channel and
  an on-call arrangement that do not exist yet (H4.1, H2.1). The `homereach_safety_alerts_overdue` metric and its alert are the only
  push, and they depend on the monitoring being wired.
- An alert is closed only by a person recording an outcome. A late check-out does not close it.
- Alerts are raised when someone looks (the list endpoint) as well as being counted from the appointments themselves, so the metric
  does not depend on anyone looking.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from homereach.domain import roles as R
from homereach.domain import safety as S
from homereach.domain.errors import DomainError, ProblemCode
from homereach.policy import matrix as PM

from . import models as M
from .audit_sink import SqlAuditSink
from .services import new_id

POLICY = S.EscalationPolicy()  # grace 15 min, then 10 min to the primary, 10 to the backup (owner to confirm, H4.1)
PRIMARY_ROLE, BACKUP_ROLE = R.ON_CALL_SUPERVISOR, R.OPERATIONS_LEADER
RESPONDERS = frozenset({PRIMARY_ROLE, BACKUP_ROLE})
OUTCOMES = ("safe", "unreachable_escalated", "emergency_called")  # the three outcomes the runbook names
CLOSED_SHOWN = timedelta(days=7)
CLOSED_LIMIT = 50
# Whoever checked in and has not checked out is still out there, whatever has happened to the booking since: a source change or a dispute
# moves the visit to `unresolved`, and an owner may even cancel it. The state is also read because the previous release sets only that.
ON_SITE = or_(M.Appointment.clinician_on_site, M.Appointment.state == "checked_in")


def _conflict(message: str) -> DomainError:
    return DomainError(ProblemCode.VERSION_CONFLICT, message)


def _audit(sink: SqlAuditSink, session: Session, actor: str, tenant: str, action: str, correlation_id: str, *, appointment_id: str,
           details: dict[str, Any]) -> int:
    return sink.append(session, kind="safety", actor=actor, tenant=tenant, action=action, purpose=PM.OPERATIONS, result="allow",
                       correlation_id=correlation_id, object=f"appointment:{appointment_id}", details=details).seq


def _check_in(session: Session, tenant: str, appt: M.Appointment) -> tuple[datetime, str]:
    """When the clinician checked in and the opaque location reference they gave then (what a responder needs to start looking)."""
    ev = session.execute(select(M.StateEventRow).where(
        M.StateEventRow.tenant_id == tenant, M.StateEventRow.machine == "appointment", M.StateEventRow.entity_id == appt.id,
        M.StateEventRow.command == "check_in").order_by(M.StateEventRow.seq.desc()).limit(1)).scalar_one_or_none()
    if ev is None:
        return appt.start, ""
    return ev.at, str((ev.evidence or {}).get("location_ref") or "")[:128]


def raise_due(session: Session, sink: SqlAuditSink, tenant: str, now: datetime, correlation_id: str) -> list[M.SafetyAlertRow]:
    """Record an alert for every appointment with a clinician still on site past planned end plus grace that has none yet. Safe to call repeatedly:
    an appointment has at most one alert, and the decision is the domain rule's."""
    has_alert = exists().where(M.SafetyAlertRow.tenant_id == M.Appointment.tenant_id, M.SafetyAlertRow.appointment_id == M.Appointment.id)
    due = session.execute(select(M.Appointment).where(
        M.Appointment.tenant_id == tenant, ON_SITE, M.Appointment.end <= now - POLICY.grace, ~has_alert).order_by(M.Appointment.end)).scalars().all()
    made: list[M.SafetyAlertRow] = []
    for appt in due:
        checked_in_at, location = _check_in(session, tenant, appt)
        alert = S.check_missed_checkout(appt.id, appt.clinician_id, appt.end,
                                        [S.CheckEvent(appt.id, "check_in", checked_in_at, True)], now, PRIMARY_ROLE, BACKUP_ROLE,
                                        policy=POLICY)
        if alert is None:
            continue
        row = M.SafetyAlertRow(id=new_id("sa"), tenant_id=tenant, appointment_id=appt.id, clinician_id=appt.clinician_id,
                               planned_end=appt.end, last_known_location_ref=location, raised_at=alert.raised_at,
                               primary_role=alert.primary, backup_role=alert.backup, welfare_check_route=alert.welfare_check_route)
        session.add(row)
        session.flush()  # two requests raising the same alert at once: one hits the unique index and gets a 409 to retry
        row.raised_audit_seq = _audit(sink, session, "system", tenant, "safety.alert.raised", correlation_id, appointment_id=appt.id,
                                      details={"alert_id": row.id, "clinician_id": appt.clinician_id,
                                               "planned_end": appt.end.isoformat()})
        made.append(row)
    return made


def get_alert(session: Session, tenant: str, alert_id: str) -> M.SafetyAlertRow:
    row = session.get(M.SafetyAlertRow, alert_id)
    if row is None or row.tenant_id != tenant:
        raise DomainError(ProblemCode.NOT_FOUND, "safety alert not found")
    return row


def _domain(row: M.SafetyAlertRow) -> S.SafetyAlert:
    return S.SafetyAlert(row.appointment_id, row.clinician_id, row.raised_at, row.primary_role, row.backup_role, row.welfare_check_route,
                         row.acknowledged_by, row.acknowledged_at, row.disposition, row.disposition_by, row.closed_at)


def state_of(row: M.SafetyAlertRow) -> str:
    return "closed" if row.closed_at is not None else "acknowledged" if row.acknowledged_at is not None else "open"


def view(row: M.SafetyAlertRow, now: datetime) -> dict[str, Any]:
    level = _domain(row).level(now, POLICY)
    respond = {"primary": row.primary_role, "backup": row.backup_role, "welfare_check": row.welfare_check_route}.get(level)
    return {
        "id": row.id, "state": state_of(row), "level": level, "respond_now": respond,
        "appointment_id": row.appointment_id, "clinician_id": row.clinician_id,
        "last_known_location_ref": row.last_known_location_ref, "planned_end": row.planned_end.isoformat(),
        "raised_at": row.raised_at.isoformat(), "minutes_open": max(0, int((now - row.raised_at).total_seconds() // 60)),
        "primary": row.primary_role, "backup": row.backup_role, "welfare_check_route": row.welfare_check_route,
        "acknowledged_by": row.acknowledged_by, "acknowledged_at": row.acknowledged_at.isoformat() if row.acknowledged_at else None,
        "disposition": row.disposition, "disposition_note": row.disposition_note, "disposition_by": row.disposition_by,
        "closed_at": row.closed_at.isoformat() if row.closed_at else None,
    }


def listing(session: Session, tenant: str, now: datetime) -> list[M.SafetyAlertRow]:
    """Open and acknowledged alerts first (oldest first), then recently closed ones for context."""
    open_rows = session.execute(select(M.SafetyAlertRow).where(M.SafetyAlertRow.tenant_id == tenant, M.SafetyAlertRow.closed_at.is_(None))
                                .order_by(M.SafetyAlertRow.raised_at)).scalars().all()
    closed = session.execute(select(M.SafetyAlertRow).where(
        M.SafetyAlertRow.tenant_id == tenant, M.SafetyAlertRow.closed_at.is_not(None), M.SafetyAlertRow.closed_at >= now - CLOSED_SHOWN)
        .order_by(M.SafetyAlertRow.closed_at.desc()).limit(CLOSED_LIMIT)).scalars().all()
    return [*open_rows, *closed]


def acknowledge(session: Session, sink: SqlAuditSink, principal: PM.Principal, row: M.SafetyAlertRow, now: datetime,
                correlation_id: str) -> M.SafetyAlertRow:
    if row.closed_at is not None:
        raise _conflict("this alert is already closed")
    if row.acknowledged_at is not None:
        raise _conflict(f"already acknowledged by {row.acknowledged_by}")  # the first acknowledgement stands
    level = _domain(row).level(now, POLICY)
    d = _domain(row)
    d.acknowledge(principal.subject, now)
    row.acknowledged_by, row.acknowledged_at = d.acknowledged_by, d.acknowledged_at
    session.flush()
    _audit(sink, session, principal.subject, principal.tenant_id, "safety.alert.acknowledge", correlation_id,
           appointment_id=row.appointment_id, details={"alert_id": row.id, "level": level})
    return row


def close(session: Session, sink: SqlAuditSink, principal: PM.Principal, row: M.SafetyAlertRow, outcome: str, note: str, now: datetime,
          correlation_id: str) -> M.SafetyAlertRow:
    """Record the outcome. Closing also counts as acknowledging (a person has taken responsibility). The outcome is immutable."""
    if outcome not in OUTCOMES:
        raise DomainError(ProblemCode.VALIDATION_ERROR, f"outcome must be one of {', '.join(OUTCOMES)}")
    if row.closed_at is not None:
        raise _conflict("this alert is already closed and its outcome cannot change")
    d = _domain(row)
    d.close(outcome, principal.subject, now)
    if row.acknowledged_at is None:
        row.acknowledged_by, row.acknowledged_at = principal.subject, now
    row.disposition, row.disposition_by, row.closed_at = d.disposition, d.disposition_by, d.closed_at
    row.disposition_note = note.strip() or None
    session.flush()
    _audit(sink, session, principal.subject, principal.tenant_id, "safety.alert.close", correlation_id,
           appointment_id=row.appointment_id, details={"alert_id": row.id, "outcome": outcome})  # the note stays on the record
    return row


def overdue(session: Session, tenant: str, now: datetime) -> int:
    """Alerts not acknowledged within the primary window, counted without relying on anyone having raised them: alerts that exist,
    plus visits with a clinician on site past end + grace + window that have no alert yet (nobody has looked since)."""
    stored = session.execute(select(func.count()).select_from(M.SafetyAlertRow).where(
        M.SafetyAlertRow.tenant_id == tenant, M.SafetyAlertRow.acknowledged_at.is_(None),
        M.SafetyAlertRow.raised_at <= now - POLICY.primary_ack)).scalar_one()
    has_alert = exists().where(M.SafetyAlertRow.tenant_id == M.Appointment.tenant_id, M.SafetyAlertRow.appointment_id == M.Appointment.id)
    unseen = session.execute(select(func.count()).select_from(M.Appointment).where(
        M.Appointment.tenant_id == tenant, ON_SITE,
        M.Appointment.end <= now - POLICY.grace - POLICY.primary_ack, ~has_alert)).scalar_one()
    return stored + unseen
