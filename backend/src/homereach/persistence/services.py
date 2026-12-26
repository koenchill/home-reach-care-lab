"""Transactional application services. Callers authorize BEFORE invoking any write (no side effects on deny).

Booking follows doc section 7: authorize role/tenant -> lock the clinician-day capacity row -> recheck referral and
source version and slot feasibility -> reserve -> write appointment intent AND outbox record -> commit. The result is a
*pending* external reservation; the worker confirms it. A DB transaction never claims to control the remote scheduler.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from homereach.domain import readiness as RD
from homereach.domain import roles as R
from homereach.domain import scheduling as S
from homereach.domain.errors import DomainError, ProblemCode
from homereach.domain.machines import APPOINTMENT, REFERRAL
from homereach.domain.timeutil import local_to_utc
from homereach.policy import Resource

from . import scores as _scores
from .models import (
    ACTIVE_APPT_STATES,
    Appointment,
    CapacityDay,
    Clinician,
    OutboxEvent,
    Referral,
    ResourcePool,
    StateEventRow,
    Tenant,
    Verification,
)

NY = "America/New_York"
LEASE = timedelta(minutes=15)


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------------------------
def get_referral(session: Session, tenant_id: str, referral_id: str) -> Referral:
    r = session.get(Referral, referral_id)
    if r is None or r.tenant_id != tenant_id:
        raise DomainError(ProblemCode.NOT_FOUND, "referral not found")
    return r


def get_appointment(session: Session, tenant_id: str, appt_id: str) -> Appointment:
    a = session.get(Appointment, appt_id)
    if a is None or a.tenant_id != tenant_id:
        raise DomainError(ProblemCode.NOT_FOUND, "appointment not found")
    return a


def referral_resource(r: Referral) -> Resource:
    return Resource(r.tenant_id, "referral", r.id, frozenset(r.assigned_to), r.sensitivity)


def appointment_resource(session: Session, a: Appointment) -> Resource:
    clin = session.get(Clinician, a.clinician_id)
    ref = session.get(Referral, a.referral_id)
    assigned = {clin.user_subject} if clin else set()
    assigned |= set(ref.assigned_to) if ref else set()
    return Resource(a.tenant_id, "appointment", a.id, frozenset(assigned), ref.sensitivity if ref else "standard")


# ---------------------------------------------------------------------------------------------
# Append-only history + transitions
# ---------------------------------------------------------------------------------------------
def _next_seq(session: Session, tenant_id: str, machine: str, entity_id: str) -> int:
    rows = session.execute(
        select(StateEventRow.seq).where(
            StateEventRow.tenant_id == tenant_id, StateEventRow.machine == machine, StateEventRow.entity_id == entity_id
        ).order_by(StateEventRow.seq.desc()).limit(1)
    ).scalar()
    return (rows or 0) + 1


def record_event(session: Session, tenant_id: str, machine: str, entity_id: str, from_state: str | None, to_state: str,
                 command: str, actor: str, at: datetime, rationale: str, evidence: dict[str, Any], correlation_id: str,
                 amends: int | None = None) -> None:
    session.add(StateEventRow(
        tenant_id=tenant_id, machine=machine, entity_id=entity_id, seq=_next_seq(session, tenant_id, machine, entity_id),
        from_state=from_state, to_state=to_state, command=command, actor=actor, at=at, rationale=rationale,
        evidence=evidence, correlation_id=correlation_id, amends=amends,
    ))
    # The change feed keeps the transition, not the rationale or the evidence text.
    from homereach.integration.cdc import capture
    feed = {"to_state": to_state, "command": command}
    if from_state:
        feed["from_state"] = from_state
    capture(session, tenant_id, origin="state", entity=machine, entity_id=entity_id, occurred_at=at, payload=feed)


def transition_referral(session: Session, ref: Referral, command: str, role: str, actor: str, now: datetime,
                        rationale: str, evidence: dict[str, Any] | None, correlation_id: str) -> Referral:
    if not rationale.strip():
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "a rationale is required for every state change")
    t = REFERRAL.apply(ref.state, command, role, evidence)
    prev = ref.state
    ref.state, ref.state_entered_at = t.to_state, now
    ref.version += 1
    if command == "place_hold":
        ref.hold_reason = str((evidence or {}).get("hold_reason", ""))[:200]
    elif t.to_state != "on_hold":
        ref.hold_reason = None
    record_event(session, ref.tenant_id, "referral", ref.id, prev, t.to_state, command, actor, now, rationale,
                 evidence or {}, correlation_id)
    return ref


def enqueue_outbox(session: Session, tenant_id: str, topic: str, key: str, payload: dict[str, Any], correlation_id: str,
                   causation_id: str | None = None, now: datetime | None = None) -> OutboxEvent:
    existing = session.execute(
        select(OutboxEvent).where(OutboxEvent.tenant_id == tenant_id, OutboxEvent.idempotency_key == key)
    ).scalars().first()
    if existing:
        return existing
    ev = OutboxEvent(id=new_id("ob"), tenant_id=tenant_id, topic=topic, idempotency_key=key, payload=payload,
                     correlation_id=correlation_id, causation_id=causation_id)
    if now is not None:  # injected clock (never the wall clock) so workers and tests agree on due times
        ev.available_at = ev.created_at = now
    session.add(ev)
    return ev


# ---------------------------------------------------------------------------------------------
# Verifications / readiness
# ---------------------------------------------------------------------------------------------
def domain_verifications(session: Session, referral_id: str) -> list[RD.Verification]:
    rows = session.execute(select(Verification).where(Verification.referral_id == referral_id)).scalars().all()
    return [RD.Verification(v.kind, v.verified_at, v.effective_from, v.expires_at, v.source_ref, v.verified_by) for v in rows]


def readiness_for(session: Session, ref: Referral, now: datetime, visit_start: datetime | None = None) -> RD.ReadinessResult:
    return RD.evaluate_readiness(domain_verifications(session, ref.id), now, visit_start, ref.requires_authorization)


def add_verification(session: Session, ref: Referral, *, kind: str, effective_from: datetime, expires_at: datetime | None,
                     source_ref: str, rationale: str, actor: str, role: str, now: datetime, correlation_id: str) -> Referral:
    if kind not in (*RD.REQUIRED_KINDS, RD.AUTHORIZATION_KIND):
        raise DomainError(ProblemCode.VALIDATION_ERROR, f"unknown verification kind '{kind}'")
    if not rationale.strip():
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "a rationale is required")
    if ref.state in ("completed", "closed"):
        raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "referral is closed")
    session.add(Verification(
        id=new_id("ver"), tenant_id=ref.tenant_id, referral_id=ref.id, kind=kind, verified_at=now,
        effective_from=effective_from, expires_at=expires_at, source_ref=source_ref, verified_by=actor, rationale=rationale,
    ))
    session.flush()
    return refresh_readiness(session, ref, now, actor, role, correlation_id, rationale)


def refresh_readiness(session: Session, ref: Referral, now: datetime, actor: str, role: str, correlation_id: str,
                      rationale: str = "readiness re-evaluated") -> Referral:
    """validation_pending -> ready when complete; ready -> validation_pending when any input expired (system)."""
    res = readiness_for(session, ref, now)
    if ref.state == "validation_pending" and res.ready:
        transition_referral(session, ref, "mark_ready", role, actor, now, rationale,
                            {"order_verified": True, "eligibility_verified": True, "agreement_recorded": True}, correlation_id)
    elif ref.state == "ready" and (res.expired or res.missing):
        transition_referral(session, ref, "expire_inputs", R.SYSTEM, "system", now, "verification expired",
                            {"expired_input": ",".join(res.expired or res.missing)}, correlation_id)
    elif ref.state == "received":
        transition_referral(session, ref, "begin_validation", R.SYSTEM, "system", now, "intake started", {}, correlation_id)
        if readiness_for(session, ref, now).ready:
            transition_referral(session, ref, "mark_ready", role, actor, now, rationale,
                                {"order_verified": True, "eligibility_verified": True, "agreement_recorded": True}, correlation_id)
    return ref


# ---------------------------------------------------------------------------------------------
# Scheduling
# ---------------------------------------------------------------------------------------------
def _interval(a: str, b: str) -> S.Interval:
    return S.Interval(datetime.fromisoformat(a), datetime.fromisoformat(b))


def build_request(ref: Referral) -> S.VisitRequest:
    return S.VisitRequest(
        referral_id=ref.id, service=ref.service, duration=timedelta(minutes=ref.duration_minutes),
        patient_region=ref.region, patient_location=ref.patient_location, patient_state=ref.patient_state,
        language=ref.language, interpreter_ok=ref.interpreter_ok,
        windows=[_interval(a, b) for a, b in ref.patient_windows], equipment=frozenset(ref.equipment),
    )


class ActiveAppointment(NamedTuple):
    """What the scheduler needs to know about one appointment that still holds a clinician and maybe a resource."""

    id: str
    clinician_id: str
    start: datetime
    end: datetime
    interpreter_pool: str | None
    location: str | None  # the patient's place for that visit; None when its referral is not found (shown to the scheduler as "unknown")
    equipment: list | None


def load_active_appointments(session: Session, tenant_id: str) -> list[ActiveAppointment]:
    """Every in-flight appointment of the tenant, and every ended one the source may still hold, with its referral's place and equipment,
    in ONE query. The builders below used to ask
    the database once per clinician, once per pool and once per appointment, so a read of slots took a number of queries that grew
    with the roster (and with the appointments). A referral of another tenant counts as not found (row-level security already made it so
    on PostgreSQL), so its place is never used."""
    rows = session.execute(
        select(Appointment.id, Appointment.clinician_id, Appointment.start, Appointment.end, Appointment.interpreter_pool,
               Referral.patient_location, Referral.equipment)
        .select_from(Appointment)
        .outerjoin(Referral, and_(Referral.id == Appointment.referral_id, Referral.tenant_id == Appointment.tenant_id))
        .where(Appointment.tenant_id == tenant_id,
               or_(Appointment.state.in_(ACTIVE_APPT_STATES), Appointment.awaiting_source_release))
        .order_by(Appointment.start, Appointment.id)
    ).all()
    return [ActiveAppointment(*r) for r in rows]


def build_clinicians(session: Session, tenant_id: str, exclude_appointment: str | None = None, *, only: str | None = None,
                     active: list[ActiveAppointment] | None = None) -> list[S.Clinician]:
    """The tenant's clinicians with their busy times. `only` limits it to one clinician (booking needs just the one it is booking);
    `active` is the result of `load_active_appointments`, so one request can share it with `build_pools`."""
    query = select(Clinician).where(Clinician.tenant_id == tenant_id)
    if only is not None:
        query = query.where(Clinician.id == only)
    clinicians = list(session.execute(query).scalars())
    if not clinicians:
        return []
    busy_by: dict[str, list[S.Busy]] = {}
    for a in load_active_appointments(session, tenant_id) if active is None else active:
        if a.id != exclude_appointment:
            busy_by.setdefault(a.clinician_id, []).append(
                S.Busy(S.Interval(a.start, a.end), a.location if a.location is not None else "unknown"))
    out = []
    for c in clinicians:
        busy = busy_by.get(c.id, [])
        out.append(S.Clinician(
            id=c.id,
            credential=S.Credential(c.license_state, c.license_ref, c.license_expires, c.license_verified, frozenset(c.scope)),
            languages=frozenset(c.languages), service_areas=frozenset(c.service_areas),
            shifts=[_interval(a, b) for a, b in c.shifts], busy=busy, home_base=c.home_base,
        ))
    return out


def build_pools(session: Session, tenant_id: str, *, active: list[ActiveAppointment] | None = None
                ) -> tuple[S.ResourcePool | None, dict[str, S.ResourcePool]]:
    interp: S.ResourcePool | None = None
    equip: dict[str, S.ResourcePool] = {}
    pools = list(session.execute(select(ResourcePool).where(ResourcePool.tenant_id == tenant_id)).scalars())
    rows = (load_active_appointments(session, tenant_id) if active is None else active) if pools else []
    for p in pools:
        pool = S.ResourcePool(p.id, p.capacity)
        for a in rows:
            uses = a.interpreter_pool == p.id or (p.kind == "equipment" and p.id in (a.equipment or []))
            if uses:
                pool.bookings.append(S.Interval(a.start, a.end))
        if p.kind == "interpreter":
            interp = pool
        else:
            equip[p.id] = pool
    return interp, equip


def feasible_slots(session: Session, ref: Referral, travel: S.TravelTimes | None = None) -> S.SlotResult:
    active = load_active_appointments(session, ref.tenant_id)
    interp, equip = build_pools(session, ref.tenant_id, active=active)
    return S.enumerate_slots(build_request(ref), build_clinicians(session, ref.tenant_id, active=active), travel or S.FixedBufferTravel(20),
                             interpreters=interp, equipment=equip)


def _lock_capacity_day(session: Session, tenant_id: str, clinician_id: str, day: date) -> int:
    row = session.get(CapacityDay, (tenant_id, clinician_id, day))
    if row is None:
        try:
            with session.begin_nested():
                session.add(CapacityDay(tenant_id=tenant_id, clinician_id=clinician_id, day=day, version=0))
        except IntegrityError:  # a concurrent booking created the row first
            session.expire_all()
            row = session.get(CapacityDay, (tenant_id, clinician_id, day))
            return row.version if row else 0
        return 0
    return row.version


def _bump_capacity_day(session: Session, tenant_id: str, clinician_id: str, day: date, seen: int) -> None:
    """Optimistic lock: only one concurrent booking per clinician-day wins; the rest get a retryable conflict."""
    res = session.execute(
        update(CapacityDay)
        .where(CapacityDay.tenant_id == tenant_id, CapacityDay.clinician_id == clinician_id, CapacityDay.day == day,
               CapacityDay.version == seen)
        .values(version=seen + 1)
    )
    if res.rowcount != 1:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "clinician-day changed concurrently; review and retry")


def book_appointment(session: Session, *, tenant_id: str, referral_id: str, clinician_id: str, start: datetime,
                     expected_referral_version: int, actor: str, role: str, rationale: str, now: datetime,
                     correlation_id: str, travel: S.TravelTimes | None = None) -> Appointment:
    if not rationale.strip():
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "a rationale is required")
    ref = get_referral(session, tenant_id, referral_id)
    if ref.version != expected_referral_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "referral changed since the proposal; review the latest state",
                          {"current_version": ref.version})
    if ref.state != "ready":
        raise DomainError(ProblemCode.REFERRAL_NOT_READY, f"referral is '{ref.state}', not ready")
    req = build_request(ref)
    end = start + req.duration
    ready = readiness_for(session, ref, now, visit_start=end)
    if not ready.ready:
        code = ProblemCode.VERIFICATION_EXPIRED if (ready.expired or ready.expires_before_visit) else ProblemCode.REFERRAL_NOT_READY
        raise DomainError(code, "required verifications are missing or expire before the visit",
                          {"missing": list(ready.missing), "expired": list(ready.expired),
                           "expires_before_visit": list(ready.expires_before_visit)})
    local_day = start.astimezone(ZoneInfo(NY)).date()
    seen = _lock_capacity_day(session, tenant_id, clinician_id, local_day)

    active = load_active_appointments(session, tenant_id)  # after the capacity-day lock, as the clinicians were before
    clin = next(iter(build_clinicians(session, tenant_id, only=clinician_id, active=active)), None)  # just the one being booked
    if clin is None:
        raise DomainError(ProblemCode.NOT_FOUND, "clinician not found")
    interp, equip = build_pools(session, tenant_id, active=active)
    travel_src = travel or S.FixedBufferTravel()
    slot = S.Slot(clinician_id, S.Interval(start, end), None, travel_src.version, True)
    if not any(i.start <= start and end <= i.end for i in clin.shifts):
        raise DomainError(ProblemCode.SLOT_INFEASIBLE, "slot is outside the clinician shift", {"reason": S.SHIFT})
    reason = S.is_slot_still_feasible(slot, req, clin, travel_src, interp, equip)
    if reason is None and not any(w.start <= start and end <= w.end for w in req.windows):
        reason = S.WINDOW
    if reason is not None:
        raise DomainError(ProblemCode.SLOT_INFEASIBLE, "slot is no longer feasible", {"reason": reason})
    pool_id = interp.id if (req.language not in clin.languages and interp is not None) else None

    appt = Appointment(
        id=new_id("apt"), tenant_id=tenant_id, referral_id=ref.id, clinician_id=clinician_id, start=start, end=end,
        state="reservation_pending", referral_version_at_booking=ref.version, interpreter_pool=pool_id,
        lease_expires_at=now + LEASE, tz=NY, created_at=now, updated_at=now,
        travel_version=travel_src.version,
        travel_minutes=travel_src.minutes(clin.home_base, req.patient_location),
    )
    session.add(appt)
    session.flush()
    _bump_capacity_day(session, tenant_id, clinician_id, local_day, seen)
    record_event(session, tenant_id, "appointment", appt.id, None, "reservation_pending", "book", actor, now, rationale,
                 {"referral_id": ref.id, "clinician_id": clinician_id}, correlation_id)
    enqueue_outbox(session, tenant_id, "schedule.writeback", booking_key(appt.id),
                   {"appointment_id": appt.id, "referral_id": ref.id, "source_version": ref.source_version}, correlation_id,
                   now=now)
    ref.version += 1
    return appt


def cancel_appointment(session: Session, appt: Appointment, *, category: str, role: str, actor: str, now: datetime,
                       rationale: str, correlation_id: str) -> Appointment:
    command = {"patient": "cancel_patient", "operational": "cancel_operational", "provider": "cancel_provider"}.get(category)
    if command is None:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "category must be patient, operational or provider")
    if not rationale.strip():
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "a rationale is required")
    _cancel_locally(session, appt, command, role, actor, now, rationale, correlation_id)
    _ask_source_to_cancel(session, appt, now, correlation_id)
    _notify_cancellation(session, appt, category, now, correlation_id)
    _reopen_referral_after_cancellation(session, appt, category, actor, now, rationale, correlation_id)
    return appt


def _cancel_locally(session: Session, appt: Appointment, command: str, role: str, actor: str, now: datetime, reason: str,
                    correlation_id: str) -> None:
    t = APPOINTMENT.apply(appt.state, command, role, {"reason": reason})
    prev = appt.state
    appt.state, appt.version, appt.change_seq, appt.updated_at = t.to_state, appt.version + 1, appt.change_seq + 1, now
    record_event(session, appt.tenant_id, "appointment", appt.id, prev, t.to_state, command, actor, now, reason,
                 {"reason": reason}, correlation_id)
    _scores.invalidate_for_appointment(session, appt.id, "appointment_cancelled", now)


def _notify_cancellation(session: Session, appt: Appointment, category: str, now: datetime, correlation_id: str) -> None:
    """The patient's notice (`run_notices`). Telling the source is `_ask_source_to_cancel`."""
    enqueue_outbox(session, appt.tenant_id, "schedule.cancel", f"cancel:{appt.id}:{appt.change_seq}",
                   {"appointment_id": appt.id, "category": category, "kind": "cancellation", "change_seq": appt.change_seq},
                   correlation_id, now=now)


def booking_key(appointment_id: str) -> str:
    """The key a booking is written to the source under, and is looked up and cancelled by."""
    return f"book:{appointment_id}:1"


def source_cancel_key(appointment_id: str) -> str:
    return f"cancel_source:{appointment_id}"


def _ask_source_to_cancel(session: Session, appt: Appointment, now: datetime, correlation_id: str) -> None:
    """The visit has ended here. Its time stays taken until the source says it let the booking go: the source may have booked it even when
    no confirmation reached us, because the worker may be waiting for the answer at this moment."""
    appt.awaiting_source_release = True
    enqueue_outbox(session, appt.tenant_id, "schedule.cancel_source", source_cancel_key(appt.id), {"appointment_id": appt.id},
                   correlation_id, now=now)


def release_at_source(appt: Appointment, now: datetime) -> None:
    """The source cancelled the booking, or has none. Only now can someone else have the time."""
    appt.awaiting_source_release, appt.version, appt.updated_at = False, appt.version + 1, now


def reject_booking(session: Session, appt: Appointment, *, reason: str, actor: str, now: datetime, correlation_id: str) -> None:
    """The source refused the booking, so it holds nothing and the time is free at once. The referral goes back to ready, and a patient
    who had been told of a visit (this one replaced it) is told that it is off."""
    ref = session.get(Referral, appt.referral_id)
    patient_expects_a_visit = ref is not None and ref.state == "scheduled"
    _cancel_locally(session, appt, "cancel_operational", R.SYSTEM, actor, now, reason, correlation_id)
    if patient_expects_a_visit:
        _notify_cancellation(session, appt, "operational", now, correlation_id)
    _reopen_referral_after_cancellation(session, appt, "operational", actor, now, reason, correlation_id)


def _reopen_referral_after_cancellation(session: Session, appt: Appointment, category: str, actor: str, now: datetime,
                                        rationale: str, correlation_id: str) -> bool:
    return _reopen_referral(session, appt, "reopen_after_cancellation", {"cancellation_category": category}, actor, now, rationale,
                            correlation_id)


def _reopen_referral(session: Session, appt: Appointment, command: str, evidence: dict[str, Any], actor: str, now: datetime,
                     rationale: str, correlation_id: str) -> bool:
    """When a visit ends without care and leaves a scheduled referral with no open visit, return it to ready so it can be booked again.

    The command is the system's, applied because of what happened to the visit. It is not a second decision the person types.
    A referral that was not scheduled, and one that still has an active or unresolved visit, is left as it is.
    """
    ref = session.get(Referral, appt.referral_id)
    if ref is None or ref.state != "scheduled":
        return False
    still_open = session.execute(select(Appointment.id).where(
        Appointment.referral_id == ref.id, Appointment.state.in_(ACTIVE_APPT_STATES))).first()
    if still_open is not None:
        return False
    transition_referral(session, ref, command, R.SYSTEM, actor, now, rationale, evidence, correlation_id)
    return True


def reschedule_appointment(session: Session, appt: Appointment, *, clinician_id: str, start: datetime,
                           expected_referral_version: int, role: str, actor: str, now: datetime, rationale: str,
                           correlation_id: str, travel: S.TravelTimes | None = None) -> tuple[Appointment, Appointment]:
    """Replace a source-confirmed visit with a new pending reservation. Does not close the referral and does not record
    completed care. The referral stays scheduled. Capacity for the previous visit is released only after source reconciliation.
    """
    if not rationale.strip():
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "a rationale is required")
    ref = get_referral(session, appt.tenant_id, appt.referral_id)
    if ref.version != expected_referral_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "referral changed since it was read; review the latest state",
                          {"current_version": ref.version})
    if ref.state != "scheduled":
        raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "the service accepts a reschedule only while the referral is scheduled",
                          {"state": ref.state})
    req = build_request(ref)
    end = start + req.duration
    ready = readiness_for(session, ref, now, visit_start=end)
    if not ready.ready:
        code = ProblemCode.VERIFICATION_EXPIRED if (ready.expired or ready.expires_before_visit) else ProblemCode.REFERRAL_NOT_READY
        raise DomainError(code, "required verifications are missing or expire before the visit",
                          {"missing": list(ready.missing), "expired": list(ready.expired),
                           "expires_before_visit": list(ready.expires_before_visit)})
    local_day = start.astimezone(ZoneInfo(NY)).date()
    seen = _lock_capacity_day(session, appt.tenant_id, clinician_id, local_day)
    active = [a for a in load_active_appointments(session, appt.tenant_id) if a.id != appt.id]
    clin = next(iter(build_clinicians(session, appt.tenant_id, only=clinician_id, active=active)), None)
    if clin is None:
        raise DomainError(ProblemCode.NOT_FOUND, "clinician not found")
    interp, equip = build_pools(session, appt.tenant_id, active=active)
    travel_src = travel or S.FixedBufferTravel()
    slot = S.Slot(clinician_id, S.Interval(start, end), None, travel_src.version, True)
    if not any(i.start <= start and end <= i.end for i in clin.shifts):
        raise DomainError(ProblemCode.SLOT_INFEASIBLE, "slot is outside the clinician shift", {"reason": S.SHIFT})
    reason = S.is_slot_still_feasible(slot, req, clin, travel_src, interp, equip)
    if reason is None and not any(w.start <= start and end <= w.end for w in req.windows):
        reason = S.WINDOW
    if reason is not None:
        raise DomainError(ProblemCode.SLOT_INFEASIBLE, "slot is no longer feasible", {"reason": reason})
    pool_id = interp.id if (req.language not in clin.languages and interp is not None) else None

    replacement_id = new_id("apt")
    # The overlap rule only ignores visits that are no longer active. Persist that change before the replacement
    # exists, including when the new slot overlaps the one being replaced.
    apply_appointment_command(session, appt, "reschedule", role, actor, now, rationale,
                              {"new_appointment_id": replacement_id}, correlation_id)
    appt.change_seq += 1
    _ask_source_to_cancel(session, appt, now, correlation_id)
    session.flush()
    _scores.invalidate_for_appointment(session, appt.id, "rescheduled", now)
    replacement = Appointment(
        id=replacement_id, tenant_id=appt.tenant_id, referral_id=ref.id, clinician_id=clinician_id, start=start, end=end,
        state="reservation_pending", referral_version_at_booking=ref.version, interpreter_pool=pool_id,
        lease_expires_at=now + LEASE, tz=NY, created_at=now, updated_at=now,
        travel_version=travel_src.version,
        travel_minutes=travel_src.minutes(clin.home_base, req.patient_location),
    )
    session.add(replacement)
    session.flush()
    _bump_capacity_day(session, appt.tenant_id, clinician_id, local_day, seen)
    record_event(session, appt.tenant_id, "appointment", replacement.id, None, "reservation_pending", "book", actor, now,
                 rationale, {"referral_id": ref.id, "clinician_id": clinician_id, "replaces": appt.id}, correlation_id)
    enqueue_outbox(session, appt.tenant_id, "schedule.writeback", booking_key(replacement.id),
                   {"appointment_id": replacement.id, "referral_id": ref.id, "source_version": ref.source_version},
                   correlation_id, now=now)
    enqueue_outbox(session, appt.tenant_id, "schedule.notify", f"reschedule:{appt.id}:{appt.change_seq}",
                   {"appointment_id": appt.id, "replacement_id": replacement.id, "kind": "reschedule",
                    "change_seq": appt.change_seq}, correlation_id, now=now)
    ref.version += 1
    return appt, replacement


def apply_appointment_command(session: Session, appt: Appointment, command: str, role: str, actor: str, now: datetime,
                              rationale: str, evidence: dict[str, Any], correlation_id: str) -> Appointment:
    t = APPOINTMENT.apply(appt.state, command, role, evidence)
    if appt.state == "unresolved" and command == "check_out" and not appt.clinician_on_site:
        raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "there is no open check-in to check out from", {"state": appt.state})
    prev = appt.state
    appt.state, appt.version = t.to_state, appt.version + 1
    if t.to_state != prev:  # a check-out from an open exception must not restart the time its owner has to resolve it
        appt.updated_at = now
    if command == "check_in":
        appt.clinician_on_site = True
    elif command in ("check_out", "mark_service_incomplete"):
        appt.clinician_on_site = False
    if command == "confirm":
        appt.external_id, appt.source_version = str(evidence["external_id"]), int(evidence["source_version"])
        appt.lease_expires_at = None
    record_event(session, appt.tenant_id, "appointment", appt.id, prev, t.to_state, command, actor, now, rationale,
                 evidence, correlation_id)
    if command in ("mark_no_show", "mark_service_incomplete"):  # the patient still needs the care
        _reopen_referral(session, appt, "reopen_after_missed_visit", {"visit_outcome": t.to_state}, actor, now, rationale, correlation_id)
    return appt


def raise_appointment_exception(session: Session, appt: Appointment, source_fact: dict[str, Any], local_fact: dict[str, Any],
                                actor: str, now: datetime, rationale: str, correlation_id: str,
                                role: str = R.SYSTEM) -> bool:
    """Move an appointment to `unresolved`: both facts are retained, capacity stays held, a reconciliation task is created.
    Returns False if the appointment is not in a state that can raise the exception (already unresolved or terminal)."""
    if appt.state not in ("reservation_pending", "source_confirmed", "checked_in", "documentation_pending"):
        return False
    t = APPOINTMENT.apply(appt.state, "raise_exception", role, {"source_fact": source_fact, "local_fact": local_fact})
    prev = appt.state
    appt.state, appt.version, appt.updated_at = t.to_state, appt.version + 1, now
    record_event(session, appt.tenant_id, "appointment", appt.id, prev, t.to_state, "raise_exception", actor, now, rationale,
                 {"source_fact": source_fact, "local_fact": local_fact}, correlation_id)
    _scores.invalidate_for_appointment(session, appt.id, "appointment_unresolved", now)
    enqueue_outbox(session, appt.tenant_id, "reconciliation.task", f"recon:{appt.id}:{appt.version}",
                   {"appointment_id": appt.id}, correlation_id, now=now)
    return True


def _schedule_referral(session: Session, appt: Appointment, actor: str, role: str, now: datetime, correlation_id: str) -> None:
    ref = session.get(Referral, appt.referral_id)
    if ref is not None and ref.state == "ready":
        transition_referral(session, ref, "schedule", role, actor, now, "appointment confirmed by the authoritative scheduler",
                            {"appointment_id": appt.id}, correlation_id)


def confirm_appointment(session: Session, appt: Appointment, *, external_id: str, source_version: int, actor: str,
                        now: datetime, correlation_id: str, role: str = R.SYSTEM) -> Appointment:
    """The authoritative scheduler acknowledged the booking: appointment -> source_confirmed, referral -> scheduled."""
    apply_appointment_command(session, appt, "confirm", role, actor, now, "source acknowledged the booking",
                              {"external_id": external_id, "source_version": source_version}, correlation_id)
    _schedule_referral(session, appt, actor, role, now, correlation_id)
    enqueue_outbox(session, appt.tenant_id, "schedule.notify", f"confirm:{appt.id}:{appt.change_seq}",
                   {"appointment_id": appt.id, "kind": "confirmation", "change_seq": appt.change_seq}, correlation_id, now=now)
    return appt


def _state_before_exception(session: Session, appt: Appointment) -> str:
    """Where a confirmed exception returns to. A visit that was under way or finished must not go back to "not started": the clinician
    could then no longer check out, and the visit note and documentation would have nowhere to go."""
    if appt.clinician_on_site:
        return "checked_in"
    arrived = session.execute(select(StateEventRow.id).where(
        StateEventRow.tenant_id == appt.tenant_id, StateEventRow.machine == "appointment", StateEventRow.entity_id == appt.id,
        StateEventRow.command == "check_in").limit(1)).first()
    return "documentation_pending" if arrived else "source_confirmed"


def resolve_appointment(session: Session, appt: Appointment, *, resolution: str, finding_kind: str, external_id: str | None,
                        source_version: int | None, resolution_ref: str, actor: str, role: str, now: datetime,
                        rationale: str, correlation_id: str) -> Appointment:
    """A named reconciliation owner closes an `unresolved` exception, citing the evidence they relied on."""
    if not rationale.strip() or not resolution_ref.strip():
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "a rationale and a resolution reference are required")
    if resolution == "confirm":
        if finding_kind != "remote_found" or not external_id or source_version is None:
            raise DomainError(ProblemCode.MISSING_EVIDENCE, "confirming requires a reconciliation finding that the source holds it")
        to = _state_before_exception(session, appt)
    elif resolution == "cancel":
        if finding_kind == "remote_found":
            raise DomainError(ProblemCode.VALIDATION_ERROR, "the source holds this booking; confirm it or cancel it at the source first")
        to = "cancelled_operational"
    else:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "resolution must be 'confirm' or 'cancel'")
    evidence = {"source_fact": {"finding": finding_kind, "external_id": external_id},
                "local_fact": {"state_before": appt.state}, "resolution_ref": resolution_ref}
    t = APPOINTMENT.apply(appt.state, "resolve", role, evidence, to=to)
    prev = appt.state
    appt.state, appt.version, appt.updated_at = t.to_state, appt.version + 1, now
    if resolution == "confirm":
        appt.external_id, appt.source_version, appt.lease_expires_at = external_id, source_version, None
    record_event(session, appt.tenant_id, "appointment", appt.id, prev, t.to_state, "resolve", actor, now, rationale,
                 evidence, correlation_id)
    if resolution == "confirm":
        _schedule_referral(session, appt, actor, R.SYSTEM, now, correlation_id)
    else:
        appt.change_seq += 1  # a notice is stored per change; the old number belongs to the confirmation already sent
        _scores.invalidate_for_appointment(session, appt.id, "appointment_cancelled", now)
        if finding_kind != "remote_absent":
            _ask_source_to_cancel(session, appt, now, correlation_id)
        _notify_cancellation(session, appt, "operational", now, correlation_id)
        _reopen_referral_after_cancellation(session, appt, "operational", actor, now, rationale, correlation_id)
    return appt


def appointment_event_count(session: Session, appt_id: str) -> int:
    return len(session.execute(select(StateEventRow.id).where(StateEventRow.entity_id == appt_id)).all())


# ---------------------------------------------------------------------------------------------
# Seeding (fictional only)
# ---------------------------------------------------------------------------------------------
def _local_iv(day: date, h1: int, h2: int) -> list[str]:
    return [local_to_utc(day, time(h1), NY).isoformat(), local_to_utc(day, time(h2), NY).isoformat()]


def seed_workspace(session: Session, tenant_id: str, owner: str, now: datetime) -> bool:
    """Seed fictional records once. Returns False (and changes nothing) if already initialised."""
    tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        tenant = Tenant(id=tenant_id, name="Synthetic Home Care Org")
        session.add(tenant)
        session.flush()  # FK parents must exist before children (no ORM relationships to order the unit of work)
    if tenant.initialized_at is not None:
        return False
    base = (now.astimezone(UTC) + timedelta(days=1)).date()
    days = [base + timedelta(days=i) for i in range(5)]
    shifts = [_local_iv(d, 9, 17) for d in days if d.weekday() < 5] or [_local_iv(days[0], 9, 17)]

    def clin(cid, subj, langs, areas, scope, state="NY", expires=date(2027, 12, 31)):
        return Clinician(id=cid, tenant_id=tenant_id, user_subject=subj, languages=langs, service_areas=areas, scope=scope,
                         license_state=state, license_ref=f"pv-{cid}", license_expires=expires,
                         license_verified=now.date() - timedelta(days=30), shifts=shifts, home_base="depot")

    session.add_all([
        clin("C-1", "clin-1", ["en"], ["north", "south"], ["skilled_visit", "wound_care"]),
        clin("C-2", "clin-2", ["en", "es"], ["north"], ["skilled_visit"]),
        clin("C-3", "clin-3", ["en"], ["north"], ["skilled_visit"], expires=now.date() - timedelta(days=1)),  # expired license
        clin("C-4", "clin-4", ["en"], ["north"], ["skilled_visit"], state="NJ"),  # out-of-state
        ResourcePool(id="interp-es", tenant_id=tenant_id, kind="interpreter", capacity=1),
        ResourcePool(id="hoyer", tenant_id=tenant_id, kind="equipment", capacity=1),
    ])
    team = sorted({owner, "coord-1", "rev-1"})
    far = now + timedelta(days=60)
    specs = [  # id, service, priority, region, lang, state, age_days, windows(day idx, h1, h2), equip, hold
        ("S-101", "skilled_visit", 1, "north", "en", "ready", 6, (0, 9, 17), [], None),
        ("S-102", "skilled_visit", 2, "north", "es", "ready", 5, (0, 9, 17), [], None),
        ("S-103", "wound_care", 2, "south", "en", "ready", 4, (1, 12, 17), [], None),
        ("S-104", "skilled_visit", 3, "north", "en", "ready", 3, (0, 13, 17), ["hoyer"], None),
        ("S-105", "skilled_visit", 3, "north", "en", "validation_pending", 2, (1, 9, 17), [], None),
        ("S-106", "skilled_visit", 2, "north", "en", "validation_pending", 8, (1, 9, 17), [], None),
        ("S-107", "skilled_visit", 1, "north", "en", "on_hold", 9, (2, 9, 17), [], "awaiting patient callback"),
        ("S-108", "wound_care", 1, "south", "en", "needs_clinical_review", 3, (2, 9, 17), [], None),
        ("S-109", "skilled_visit", 3, "east", "en", "ready", 7, (0, 9, 17), [], None),  # outside every service area
        ("S-110", "skilled_visit", 3, "north", "en", "ready", 1, (3, 9, 17), [], None),
    ]
    for rid, svc, prio, region, lang, state, age, (di, h1, h2), equip, hold in specs:
        d = days[min(di, len(days) - 1)]
        session.add(Referral(
            id=rid, tenant_id=tenant_id, source_ref=f"syn-{rid}", patient_ref=f"pt-{hashlib.sha1(rid.encode()).hexdigest()[:10]}",
            state=state, service=svc, service_priority=prio, region=region, language=lang, interpreter_ok=(lang != "en"),
            patient_location=f"loc-{rid}", patient_windows=[_local_iv(d, h1, h2)], equipment=equip, assigned_to=team,
            hold_reason=hold, received_at=now - timedelta(days=age), state_entered_at=now - timedelta(days=age), version=1,
        ))
        if state in ("ready", "needs_clinical_review", "on_hold") or rid == "S-106":
            kinds = ["order", "eligibility", "agreement", "supporting_data"]
            if rid == "S-106":
                kinds = ["order", "agreement"]  # missing eligibility/supporting data
            for k in kinds:
                session.add(Verification(
                    id=new_id("ver"), tenant_id=tenant_id, referral_id=rid, kind=k, verified_at=now - timedelta(days=age),
                    effective_from=now - timedelta(days=age), expires_at=far, source_ref=f"syn-ver-{rid}-{k}",
                    verified_by="coord-1", rationale="seeded fictional verification"))
    tenant.initialized_at = now
    return True
