"""Read-only source ingestion (doc phase 3).

Guarantees:
* append-only inbound log: every received event is stored (applied, superseded, duplicate or quarantined);
* monotonic precedence per (source_system, source_ref): a lower version is stored as superseded and never applied; the same
  version with different content is quarantined as a conflict; an identical replay is recorded as a duplicate;
* quarantine keeps only a payload hash and offending key names (never the payload) and never blocks the cursor;
* the cursor advances only AFTER the whole batch is persisted, in the same transaction: a crash re-reads the batch and
  idempotent handling prevents double application;
* identity is never auto-merged: ambiguous matches open an IdentityReview and the referral waits in `received`;
* material source changes after readiness/booking re-open validation or raise an `unresolved` exception: source and local
  facts are retained, capacity stays held, and a named human owner resolves it.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from homereach.domain import roles as R
from homereach.domain.errors import DomainError, ProblemCode
from homereach.persistence import scores
from homereach.persistence import services as svc
from homereach.persistence.models import (
    ACTIVE_APPT_STATES,
    AccessDisclosureLog,
    Appointment,
    IdentityReview,
    InboundEvent,
    IngestCursor,
    LegalHold,
    PatientIdentity,
    Referral,
)

from .mapping import MATERIAL, MappingError, ParsedEvent, parse_event, payload_hash
from .ports import SourceAdapter

JOB_ACTOR = "job:ingest"
TERMINAL_REFERRAL = ("completed", "closed")


@dataclass
class IngestResult:
    fetched: int = 0
    applied: int = 0
    superseded: int = 0
    duplicates: int = 0
    quarantined: int = 0
    identity_reviews: int = 0
    exceptions_raised: int = 0
    next_cursor: str = ""
    notes: list[str] = field(default_factory=list)


def _store(session: Session, tenant: str, system: str, ref: str, ver: int, etype: str, h: str, payload: dict[str, Any],
           status: str, reason: str, cursor: str, now: datetime) -> InboundEvent:
    row = InboundEvent(id=svc.new_id("in"), tenant_id=tenant, source_system=system, source_ref=ref, source_version=ver,
                       event_type=etype, payload_hash=h, payload=payload, status=status, reason=reason[:300], cursor=cursor,
                       received_at=now)
    session.add(row)
    return row


def _latest_version(session: Session, tenant: str, system: str, ref: str) -> int | None:
    rows = session.execute(
        select(InboundEvent.source_version).where(
            InboundEvent.tenant_id == tenant, InboundEvent.source_system == system, InboundEvent.source_ref == ref,
            InboundEvent.status == "applied").order_by(InboundEvent.source_version.desc()).limit(1)
    ).scalar()
    return rows


def _patient_ref(tenant: str, itok: str) -> str:
    return "pt-" + hashlib.sha256(f"{tenant}:{itok}".encode()).hexdigest()[:10]


def resolve_identity(session: Session, tenant: str, itok: str, dtok: str, now: datetime) -> tuple[str, str | None, str | None]:
    """Returns (patient_ref, review_reason, candidate_patient_ref). Ambiguity never merges; it asks a human."""
    by_id = session.execute(select(PatientIdentity).where(
        PatientIdentity.tenant_id == tenant, PatientIdentity.identifier_token == itok)).scalars().first()
    if by_id is not None:
        if by_id.demographic_token == dtok:
            return by_id.patient_ref, None, None
        return _patient_ref(tenant, itok + ":conflict"), "identifier_conflict", by_id.patient_ref
    twin = session.execute(select(PatientIdentity).where(
        PatientIdentity.tenant_id == tenant, PatientIdentity.demographic_token == dtok)).scalars().first()
    pref = _patient_ref(tenant, itok)
    session.add(PatientIdentity(id=svc.new_id("pid"), tenant_id=tenant, patient_ref=pref, identifier_token=itok,
                                demographic_token=dtok, created_at=now))
    session.flush()
    if twin is not None:
        return pref, "possible_duplicate", twin.patient_ref
    return pref, None, None


def _referral_for(session: Session, tenant: str, system: str, ref: str) -> Referral | None:
    return session.execute(select(Referral).where(
        Referral.tenant_id == tenant, Referral.source_system == system, Referral.source_ref == ref)).scalars().first()


def _active_appointments(session: Session, ref: Referral) -> list[Appointment]:
    return list(session.execute(select(Appointment).where(
        Appointment.referral_id == ref.id, Appointment.state.in_(ACTIVE_APPT_STATES))).scalars())


def _raise_exception(session: Session, appt: Appointment, source_fact: dict, local_fact: dict, now: datetime, corr: str) -> bool:
    return svc.raise_appointment_exception(session, appt, source_fact, local_fact, JOB_ACTOR, now,
                                           "source change conflicts with the local booking", corr)

def _create_referral(session: Session, tenant: str, system: str, p: ParsedEvent, intake_team: list[str], now: datetime,
                     corr: str, res: IngestResult) -> Referral:
    assert p.identifier_token and p.demographic_token
    pref, review_reason, candidate = resolve_identity(session, tenant, p.identifier_token, p.demographic_token, now)
    f = p.fields
    received = datetime.fromisoformat(f["authored_on"]) if f.get("authored_on") else now
    ref = Referral(
        id=svc.new_id("ref"), tenant_id=tenant, version=1, source_system=system, source_ref=p.source_ref,
        source_version=p.source_version, patient_ref=pref, state="received", state_entered_at=now, service=f["service"],
        service_priority=f["service_priority"], region=f["region"], patient_state=f["patient_state"],
        patient_location=f"loc-{p.source_ref}"[:64], language=f["language"], interpreter_ok=f["interpreter_ok"],
        duration_minutes=f["duration_minutes"], requires_authorization=f["requires_authorization"],
        patient_windows=f["windows"], equipment=f["equipment"], assigned_to=sorted(intake_team),
        sensitivity=f["sensitivity"], received_at=received, ingested_at=now,
    )
    session.add(ref)
    session.flush()
    svc.record_event(session, tenant, "referral", ref.id, None, "received", "ingest", JOB_ACTOR, now,
                     "referral received from source", {"source_ref": p.source_ref, "source_version": p.source_version}, corr)
    if review_reason is None:
        svc.transition_referral(session, ref, "begin_validation", R.SYSTEM, JOB_ACTOR, now,
                                "ingested; verification tasks created", None, corr)
    else:
        ref.hold_reason = "identity review pending" if review_reason == "possible_duplicate" else \
            "source identifier conflict: correct at source or link"
        session.add(IdentityReview(id=svc.new_id("idr"), tenant_id=tenant, referral_id=ref.id,
                                   candidate_patient_ref=candidate or "", identifier_token=p.identifier_token,
                                   demographic_token=p.demographic_token, reason=review_reason, created_at=now))
        res.identity_reviews += 1
    return ref


def _changed(ref: Referral, f: dict[str, Any]) -> list[str]:
    cur = {"service": ref.service, "language": ref.language, "interpreter_ok": ref.interpreter_ok,
           "duration_minutes": ref.duration_minutes, "equipment": sorted(ref.equipment or []),
           "windows": ref.patient_windows, "requires_authorization": ref.requires_authorization,
           "region": ref.region, "service_priority": ref.service_priority, "sensitivity": ref.sensitivity}
    new = {k: f[k] for k in ("service", "language", "interpreter_ok", "duration_minutes", "equipment", "windows",
                             "requires_authorization", "region", "service_priority", "sensitivity")}
    return sorted(k for k in cur if cur[k] != new[k])


def _apply_update(session: Session, ref: Referral, p: ParsedEvent, now: datetime, corr: str,
                  res: IngestResult) -> tuple[str, list[str]]:
    f = p.fields
    changed = _changed(ref, f)
    material = [c for c in changed if c in MATERIAL]
    prev_state = ref.state
    ref.service, ref.language, ref.interpreter_ok = f["service"], f["language"], f["interpreter_ok"]
    ref.duration_minutes, ref.equipment, ref.patient_windows = f["duration_minutes"], f["equipment"], f["windows"]
    ref.requires_authorization, ref.region = f["requires_authorization"], f["region"]
    ref.service_priority, ref.sensitivity = f["service_priority"], f["sensitivity"]
    ref.source_version = p.source_version
    ref.version += 1
    scores.invalidate_for_referral(session, ref.id, "source_correction", now)
    svc.record_event(session, ref.tenant_id, "referral", ref.id, prev_state, prev_state, "source_update", JOB_ACTOR, now,
                     "source system amended the referral",
                     {"changed": changed, "material": material, "source_version": p.source_version}, corr)
    if material:
        if ref.state == "ready":
            svc.transition_referral(session, ref, "expire_inputs", R.SYSTEM, JOB_ACTOR, now,
                                    "material source change; verification must be re-confirmed",
                                    {"expired_input": "source_change:" + ",".join(material)}, corr)
        for appt in _active_appointments(session, ref):
            if _raise_exception(session, appt, {"changed": material, "source_version": p.source_version},
                                {"appointment_start": appt.start.isoformat(), "referral_version_at_booking":
                                 appt.referral_version_at_booking}, now, corr):
                res.exceptions_raised += 1
        svc.enqueue_outbox(session, ref.tenant_id, "referral.source_changed", f"srcchg:{ref.id}:{p.source_version}",
                           {"referral_id": ref.id, "changed": material}, corr, now=now)
    return ("material" if material else "minor"), changed


def _apply_cancel(session: Session, ref: Referral, p: ParsedEvent, now: datetime, corr: str, res: IngestResult) -> None:
    ref.source_version = p.source_version
    scores.invalidate_for_referral(session, ref.id, "source_correction", now)
    reason = p.fields.get("reason_code", "withdrawn")
    if ref.state == "ready":
        svc.transition_referral(session, ref, "expire_inputs", R.SYSTEM, JOB_ACTOR, now,
                                "source reports the order withdrawn; coordinator must confirm closure",
                                {"expired_input": "source_withdrawn"}, corr)
    else:
        ref.version += 1
        svc.record_event(session, ref.tenant_id, "referral", ref.id, ref.state, ref.state, "source_withdrawal_notice",
                         JOB_ACTOR, now, "source reports the order withdrawn", {"reason_code": reason}, corr)
    ref.hold_reason = (f"source reports withdrawal ({reason}); coordinator to confirm closure")[:200]
    for appt in _active_appointments(session, ref):
        if _raise_exception(session, appt, {"withdrawn": True, "source_version": p.source_version},
                            {"appointment_start": appt.start.isoformat()}, now, corr):
            res.exceptions_raised += 1
    svc.enqueue_outbox(session, ref.tenant_id, "referral.source_withdrawn", f"srcwd:{ref.id}:{p.source_version}",
                       {"referral_id": ref.id, "reason_code": reason}, corr, now=now)


def ingest_batch(session: Session, adapter: SourceAdapter, tenant_id: str, now: datetime, correlation_id: str,
                 intake_team: list[str], limit: int = 50) -> IngestResult:
    """One transactional batch. The caller must have authorized `job.ingest_source_event` and commits on return."""
    system = adapter.source_system
    cur = session.get(IngestCursor, (tenant_id, system))
    if cur is None:
        cur = IngestCursor(tenant_id=tenant_id, source_system=system, cursor="", updated_at=now)
        session.add(cur)
        session.flush()
    batch = adapter.fetch(cur.cursor, limit)
    res = IngestResult(fetched=len(batch.events), next_cursor=batch.next_cursor)

    for raw in batch.events:
        h = payload_hash(raw.body)
        try:
            p = parse_event(raw.body)
        except MappingError as e:
            body = raw.body if isinstance(raw.body, dict) else {}
            rid = body.get("id") if isinstance(body.get("id"), str) and len(body.get("id")) <= 64 else "unknown"
            rver = body.get("version") if isinstance(body.get("version"), int) and not isinstance(body.get("version"), bool) else 0
            _store(session, tenant_id, system, rid, rver, str(body.get("event_type", "unknown"))[:48], h,
                   {"rejected_keys": list(e.keys)}, "quarantined", e.reason, raw.cursor, now)
            res.quarantined += 1
            continue

        dup = session.execute(select(InboundEvent.id).where(
            InboundEvent.tenant_id == tenant_id, InboundEvent.source_system == system,
            InboundEvent.source_ref == p.source_ref, InboundEvent.source_version == p.source_version,
            InboundEvent.payload_hash == h, InboundEvent.status.in_(("applied", "duplicate", "superseded")))).first()
        if dup:
            _store(session, tenant_id, system, p.source_ref, p.source_version, p.event_type, h, {}, "duplicate",
                   "identical replay", raw.cursor, now)
            res.duplicates += 1
            continue

        latest = _latest_version(session, tenant_id, system, p.source_ref)
        if latest is not None and p.source_version < latest:
            _store(session, tenant_id, system, p.source_ref, p.source_version, p.event_type, h, {}, "superseded",
                   f"older than applied version {latest}", raw.cursor, now)
            res.superseded += 1
            continue
        if latest is not None and p.source_version == latest:
            _store(session, tenant_id, system, p.source_ref, p.source_version, p.event_type, h,
                   {"rejected_keys": []}, "quarantined", "different content at an already-applied version", raw.cursor, now)
            res.quarantined += 1
            continue

        existing = _referral_for(session, tenant_id, system, p.source_ref)
        reason = ""
        if p.event_type == "referral.cancelled":
            if existing is None:
                _store(session, tenant_id, system, p.source_ref, p.source_version, p.event_type, h,
                       {"rejected_keys": []}, "quarantined", "cancellation for an unknown referral", raw.cursor, now)
                res.quarantined += 1
                continue
            if existing.state in TERMINAL_REFERRAL:
                _store(session, tenant_id, system, p.source_ref, p.source_version, p.event_type, h, {}, "superseded",
                       "referral already closed locally", raw.cursor, now)
                res.superseded += 1
                continue
            _apply_cancel(session, existing, p, now, correlation_id, res)
            reason = "withdrawal noted; closure awaits a coordinator"
            payload: dict[str, Any] = {"reason_code": p.fields.get("reason_code")}
        elif existing is None:
            _create_referral(session, tenant_id, system, p, intake_team, now, correlation_id, res)
            payload = {k: v for k, v in p.fields.items() if k != "windows"} | {"window_count": len(p.fields["windows"])}
        else:
            if existing.state in TERMINAL_REFERRAL:
                _store(session, tenant_id, system, p.source_ref, p.source_version, p.event_type, h, {}, "superseded",
                       "referral already closed locally", raw.cursor, now)
                res.superseded += 1
                continue
            tokens = {i.identifier_token for i in session.execute(select(PatientIdentity).where(
                PatientIdentity.tenant_id == tenant_id, PatientIdentity.patient_ref == existing.patient_ref)).scalars()}
            if p.identifier_token and tokens and p.identifier_token not in tokens:
                _store(session, tenant_id, system, p.source_ref, p.source_version, p.event_type, h,
                       {"rejected_keys": []}, "quarantined", "subject changed on an existing referral", raw.cursor, now)
                res.quarantined += 1
                continue
            kind, changed = _apply_update(session, existing, p, now, correlation_id, res)
            reason = f"{kind} update"
            payload = {"changed": changed}
        _store(session, tenant_id, system, p.source_ref, p.source_version, p.event_type, h, payload, "applied", reason,
               raw.cursor, now)
        res.applied += 1

    cur.cursor, cur.updated_at = batch.next_cursor, now  # only after every event above is persisted
    session.flush()
    return res


# ---- identity review decisions (human) ---------------------------------------------------------
def _move_patient(session: Session, tenant: str, old: str, new: str) -> dict[str, int]:
    """Everything that names the patient follows the link. A legal hold left on the old reference would protect nothing, and a disclosure
    left there would be missing from the patient's accounting."""
    if old == new:
        return {}
    moved = 0
    for r in session.execute(select(Referral).where(Referral.tenant_id == tenant, Referral.patient_ref == old)).scalars():
        r.patient_ref = new
        moved += 1
    counts = {"referrals": moved}
    for name, model, column, *where in (
        ("identities", PatientIdentity, PatientIdentity.patient_ref),
        ("legal_holds", LegalHold, LegalHold.scope_ref, LegalHold.scope_kind == "patient"),
        ("disclosures", AccessDisclosureLog, AccessDisclosureLog.patient_ref),
        ("open_reviews", IdentityReview, IdentityReview.candidate_patient_ref, IdentityReview.status == "pending"),
    ):
        done = session.execute(update(model).where(model.tenant_id == tenant, column == old, *where).values({column.key: new}))
        counts[name] = done.rowcount
    return counts


def decide_identity_review(session: Session, review: IdentityReview, decision: str, actor: str, role: str, now: datetime,
                           rationale: str, correlation_id: str) -> dict[str, int]:
    """Returns how many records of each kind now name the surviving patient (empty when nothing was linked)."""
    if review.status != "pending":
        raise DomainError(ProblemCode.VERSION_CONFLICT, "this identity review was already decided")
    if decision not in ("link", "distinct"):
        raise DomainError(ProblemCode.VALIDATION_ERROR, "decision must be 'link' or 'distinct'")
    if not rationale.strip():
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "a rationale is required")
    ref = session.get(Referral, review.referral_id)
    if ref is None or ref.tenant_id != review.tenant_id:
        raise DomainError(ProblemCode.NOT_FOUND, "referral not found")
    if decision == "distinct" and review.reason == "identifier_conflict":
        raise DomainError(ProblemCode.VALIDATION_ERROR,
                          "the source issued this identifier to the existing patient; correct it at the source or link")
    moved: dict[str, int] = {}
    if decision == "link":
        old = ref.patient_ref
        ident = session.execute(select(PatientIdentity).where(
            PatientIdentity.tenant_id == review.tenant_id,
            PatientIdentity.identifier_token == review.identifier_token)).scalars().first()
        if ident is not None:
            ident.patient_ref = review.candidate_patient_ref
        moved = _move_patient(session, review.tenant_id, old, review.candidate_patient_ref)
    review.status = "linked" if decision == "link" else "distinct"
    review.decided_by, review.decided_at, review.rationale = actor, now, rationale[:500]
    if ref.state == "received":
        svc.transition_referral(session, ref, "begin_validation", role, actor, now,
                                f"identity review decided: {review.status}", None, correlation_id)
    else:
        ref.hold_reason = None
    return moved


def match_policy() -> dict:
    """No automatic match threshold is approved. A person records link or distinct (Appendix A #24, INT-6)."""
    return {"automatic": False, "thresholds_approved": False, "decision": "a person records link or distinct"}
