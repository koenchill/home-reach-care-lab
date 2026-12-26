"""Versioned domain API (`/api/v1`). Every route authorizes via the matrix BEFORE any write and never exposes a model score in
lists or queue order. Asynchronous source actions return 202 with a pending state, never a fabricated confirmation."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Header, Query, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import and_, delete, func, or_, select

from homereach.domain import offline as OFF
from homereach.domain import readiness as RD
from homereach.domain import roles as R
from homereach.domain.errors import DomainError, ProblemCode
from homereach.persistence import disclosures as DL
from homereach.persistence import epoch
from homereach.persistence import models as M
from homereach.persistence import services as svc
from homereach.policy import matrix as PM
from homereach.security.keyring import KeyRing, as_ring

from .context import Ctx, CtxDep

router = APIRouter(prefix="/api/v1")
NY = ZoneInfo("America/New_York")

NEXT_ACTION = {
    "received": "Begin validation",
    "validation_pending": "Complete required verifications",
    "ready": "Review feasible slots and propose a visit",
    "needs_clinical_review": "Awaiting clinical reviewer disposition",
    "on_hold": "Resolve hold reason, then resume",
    "scheduled": "Visit planned; confirm completion after the visit",
    "completed": "None",
    "closed": "None",
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VerificationIn(Strict):
    kind: str
    effective_from: AwareDatetime
    expires_at: AwareDatetime | None = None
    source_ref: str = Field(min_length=1, max_length=128)
    rationale: str = Field(min_length=1, max_length=500)


class HoldIn(Strict):
    hold_reason: str = Field(min_length=1, max_length=200)
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int


class ResumeIn(Strict):
    resume_reason: str = Field(min_length=1, max_length=200)
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int


class FlagReviewIn(Strict):
    trigger: str = Field(min_length=1, max_length=200)
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int


class ClinicalClearIn(Strict):
    disposition: str
    reviewer_id: str = Field(min_length=1, max_length=64)
    evidence_ref: str = Field(min_length=1, max_length=128)
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int


class ProposalIn(Strict):
    referral_id: str
    limit: int = Field(default=10, ge=1, le=50)


class BookIn(Strict):
    referral_id: str
    clinician_id: str
    start: AwareDatetime
    expected_referral_version: int
    rationale: str = Field(min_length=1, max_length=500)


class CancelIn(Strict):
    category: str
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int


class RescheduleIn(Strict):
    clinician_id: str = Field(min_length=1, max_length=64)
    start: AwareDatetime
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int
    expected_referral_version: int


class CheckInIn(Strict):
    kind: str  # check_in | check_out
    occurred_at: AwareDatetime
    location_ref: str = Field(default="gps-ref", max_length=64)


class CompleteVisitIn(Strict):
    encounter_reference: str = Field(min_length=1, max_length=128)
    authenticated_evidence: str = Field(min_length=1, max_length=128)
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int


class NoShowIn(Strict):
    attempt_log: str = Field(min_length=1, max_length=500)
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int


class IncompleteServiceIn(Strict):
    reason: str = Field(min_length=1, max_length=500)
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int


class LeaseIn(Strict):
    device_id: str = Field(min_length=3, max_length=64)
    shift_end: AwareDatetime


class QueuedIn(Strict):
    client_event_id: str = Field(min_length=6, max_length=64)
    action: str
    appointment_id: str
    occurred_at: AwareDatetime
    base_assignment_version: int = 1
    payload: dict[str, Any] = Field(default_factory=dict)


class SyncIn(Strict):
    lease_token: str
    device_id: str
    events: list[QueuedIn] = Field(max_length=100)


class EmptyIn(Strict):
    pass


class AdvanceEpochIn(Strict):
    expected_epoch: int = Field(ge=0)
    rationale: str = Field(min_length=1, max_length=500)


# ---- views ---------------------------------------------------------------------------------------
def _age_days(ref: M.Referral, now: datetime) -> float:
    return round((now - ref.received_at).total_seconds() / 86400, 1)


def referral_view(ref: M.Referral, now: datetime, detail: bool = False, blocked: dict | None = None) -> dict:
    sla = RD.sla_status(ref.id, ref.state, ref.state_entered_at, now)
    v = {
        "id": ref.id, "service": ref.service, "state": ref.state, "service_priority": ref.service_priority,
        "waiting_days": _age_days(ref, now), "language": ref.language, "region": ref.region, "hold_reason": ref.hold_reason,
        "next_action": NEXT_ACTION.get(ref.state, ""), "version": ref.version,
        "sla": {"breached": sla.breached, "due_at": sla.due_at.isoformat()} if sla else None,
    }
    if blocked is not None:
        v["why_blocked"] = blocked
    if detail:
        v["source_version"] = ref.source_version
        v["interpreter_ok"] = ref.interpreter_ok
        v["requires_authorization"] = ref.requires_authorization
        v["received_at"] = ref.received_at.isoformat()
    return v  # NOTE: no model score, ever, in list/detail-by-default views


def appointment_view(a: M.Appointment) -> dict:
    labels = {"reservation_pending": "reserved (pending source confirmation)", "source_confirmed": "confirmed"}
    label = labels.get(a.state, a.state) + (" (time held until the source releases it)" if a.awaiting_source_release else "")
    return {
        "id": a.id, "referral_id": a.referral_id, "clinician_id": a.clinician_id, "start": a.start.isoformat(),
        "end": a.end.isoformat(), "timezone": a.tz, "state": a.state, "display_state": label,
        "version": a.version, "external_id": a.external_id, "awaiting_source_release": a.awaiting_source_release,
        "lease_expires_at": a.lease_expires_at.isoformat() if a.lease_expires_at else None,
        "travel_minutes": a.travel_minutes,
    }


def _blocked(ctx: Ctx, ref: M.Referral) -> dict | None:
    if ref.state in ("ready", "completed", "closed", "scheduled"):
        return None
    res = svc.readiness_for(ctx.session, ref, ctx.now)
    return {"missing": list(res.missing), "expired": list(res.expired), "hold_reason": ref.hold_reason}


# ---- workspace -----------------------------------------------------------------------------------
CLOSED_STATES = ("completed", "closed")


LIST_PAGE_DEFAULT = 100  # rows in one page of a list that grows over the years (legal holds, identity reviews, disclosures)
LIST_PAGE_MAX = 500


def _keyset(ctx: Ctx, query: Any, keys: tuple[Any, ...], scope: Any, cursor: str | None, limit: int) -> tuple[list[Any], str | None]:
    """One page of `query` in the order of `keys`, whose last key is the row's unique id (so the order is total and a page boundary is
    never ambiguous). The cursor is the id of the last row of the previous page; `scope` is a condition that every row, including the
    cursor's, must meet (the tenant, and for the disclosure log the patient), so a cursor from another list is refused. Costs one
    indexed query for the page however long the list is. A cursor naming a row that has since left the list still works (its position is
    read from the row); one that never existed is a 422."""
    query = query.order_by(*keys)
    if cursor:
        at = ctx.session.execute(select(*keys[:-1]).where(scope, keys[-1] == cursor)).first()
        if at is None:
            raise DomainError(ProblemCode.VALIDATION_ERROR, "unknown cursor")
        values = (*at, cursor)
        query = query.where(or_(*[
            and_(*[keys[j] == values[j] for j in range(i)], keys[i] > values[i]) for i in range(len(keys))]))
    rows = list(ctx.session.execute(query.limit(limit + 1)).scalars())
    page = rows[:limit]
    return page, (page[-1].id if len(rows) > limit else None)


def _keyset_page(ctx: Ctx, query: Any, cursor: str | None, limit: int) -> tuple[list[M.Referral], str | None]:
    """One page of referrals in queue order: assigned service priority, then waiting age, then id."""
    return _keyset(ctx, query, (M.Referral.service_priority, M.Referral.received_at, M.Referral.id), M.Referral.tenant_id == ctx.tenant,
                   cursor, limit)


@router.get("/workspace")
def get_workspace(ctx: CtxDep, cursor: str | None = None, limit: int | None = Query(None, ge=1)) -> dict:
    """The worklist, one page at a time. The summary always describes the WHOLE open queue (counts, denominator, stale holds), so a short
    page never reads as a short queue; `page` says how many are shown, how many are open and where the next page starts. The page size
    defaults to `HOMEREACH_WORKSPACE_PAGE_SIZE` and cannot exceed `HOMEREACH_WORKSPACE_PAGE_MAX`."""
    ctx.authorize("workspace.read", None, PM.OPERATIONS)
    settings = ctx.app_state.settings
    size = min(limit or settings.workspace_page_size, settings.workspace_page_max)
    mine = M.Referral.tenant_id == ctx.tenant
    counts = {state: n for state, n in ctx.session.execute(
        select(M.Referral.state, func.count()).where(mine).group_by(M.Referral.state)).all()}
    open_total = sum(n for state, n in counts.items() if state not in CLOSED_STATES)
    breached = or_(*[and_(M.Referral.state == state, M.Referral.state_entered_at <= ctx.now - limit_)
                     for state, limit_ in RD.STATE_SLA.items() if state not in CLOSED_STATES])
    stale = RD.stale_queue(
        [(i, s, at) for i, s, at in ctx.session.execute(
            select(M.Referral.id, M.Referral.state, M.Referral.state_entered_at).where(mine, breached)).all()], ctx.now)
    page, next_cursor = _keyset_page(ctx, select(M.Referral).where(mine, M.Referral.state.notin_(CLOSED_STATES)), cursor, size)
    return {
        "summary": {"counts_by_state": counts, "denominator": open_total, "window": "all open referrals as of request time",
                    "stale_holds": [s.referral_id for s in stale]},
        "queue": [referral_view(r, ctx.now, blocked=_blocked(ctx, r)) for r in page],
        "page": {"limit": size, "returned": len(page), "total_open": open_total, "next_cursor": next_cursor},
        "queue_order": "assigned service priority, then waiting age",
        "as_of": ctx.now.isoformat(),
    }


@router.post("/workspace/initialize")
def initialize(ctx: CtxDep, body: EmptyIn) -> dict:
    ctx.authorize("workspace.read", None, PM.OPERATIONS, kind="decision")
    created = svc.seed_workspace(ctx.session, ctx.tenant, ctx.actor, ctx.now)
    return {"initialized": created, "message": "Seeded fictional records." if created else "Workspace already initialized; unchanged."}


@router.post("/workspace/reset")
def reset_workspace(ctx: CtxDep, body: EmptyIn) -> dict:
    """Demo/test only. Refused in production. Deliberately keeps the disclosure log, score display log and audit chain:
    who saw what is a record about people, not workspace data."""
    ctx.authorize("admin.reset_workspace", None, PM.ADMIN)
    if ctx.app_state.settings.env == "production":
        raise DomainError(ProblemCode.AUTHORIZATION_DENIED, "workspace reset is disabled in production")
    for model in (M.InterventionLog, M.ExperimentAssignment, M.ExperimentDef, M.ScoreInstance,
                  M.Verification, M.StateEventRow, M.OutboxEvent, M.IdempotencyReceipt, M.CapacityDay,
                  M.OfflineEvent, M.ReconciliationFinding, M.IdentityReview, M.InboundEvent, M.IngestCursor, M.Appointment,
                  M.Referral, M.PatientIdentity, M.ResourcePool, M.Clinician):
        ctx.session.execute(delete(model).where(model.tenant_id == ctx.tenant))
    t = ctx.session.get(M.Tenant, ctx.tenant)
    if t:
        t.initialized_at = None
    return {"reset": True}


REF_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$"


class LegalHoldIn(Strict):
    scope_kind: str = Field(pattern=r"^(tenant|patient|referral)$")
    scope_ref: str | None = Field(default=None, min_length=1, max_length=64)
    matter_ref: str = Field(pattern=REF_PATTERN)  # opaque case or ticket id; never free text or identifiers
    rationale: str = Field(min_length=1, max_length=500)


class LegalHoldReleaseIn(Strict):
    release_ref: str = Field(pattern=REF_PATTERN)
    rationale: str = Field(min_length=1, max_length=500)


def legal_hold_view(h: M.LegalHold) -> dict:
    return {"id": h.id, "scope_kind": h.scope_kind, "scope_ref": h.scope_ref, "matter_ref": h.matter_ref,
            "placed_by": h.placed_by, "placed_at": h.placed_at.isoformat(), "active": h.released_at is None,
            "released_by": h.released_by, "released_at": h.released_at.isoformat() if h.released_at else None,
            "release_ref": h.release_ref}


@router.get("/legal-holds")
def list_legal_holds(ctx: CtxDep, active_only: bool = True, cursor: str | None = None,
                     limit: int = Query(LIST_PAGE_DEFAULT, ge=1, le=LIST_PAGE_MAX)) -> dict:
    """Oldest first. `next_cursor` is null on the last page: a list is never cut short without saying so."""
    ctx.authorize("legalhold.read", None, PM.PRIVACY)
    q = select(M.LegalHold).where(M.LegalHold.tenant_id == ctx.tenant)
    if active_only:
        q = q.where(M.LegalHold.released_at.is_(None))
    rows, nxt = _keyset(ctx, q, (M.LegalHold.placed_at, M.LegalHold.id), M.LegalHold.tenant_id == ctx.tenant, cursor, limit)
    return {"items": [legal_hold_view(h) for h in rows], "next_cursor": nxt}


@router.post("/legal-holds", status_code=201)
def place_legal_hold(body: LegalHoldIn, ctx: CtxDep) -> dict:
    """A hold stops the retention purge for its scope (whole tenant, one patient, or one referral)."""
    if body.scope_kind == "tenant":
        if body.scope_ref not in (None, "*"):
            raise DomainError(ProblemCode.VALIDATION_ERROR, "a tenant-wide hold takes no scope_ref")
        ref = "*"
    elif body.scope_ref is None:
        raise DomainError(ProblemCode.VALIDATION_ERROR, f"a {body.scope_kind} hold needs a scope_ref")
    else:
        ref = body.scope_ref
    ctx.authorize("legalhold.place", None, PM.PRIVACY,
                  details={"scope_kind": body.scope_kind, "matter_ref": body.matter_ref, "rationale": body.rationale})
    h = M.LegalHold(id=svc.new_id("lh"), tenant_id=ctx.tenant, scope_kind=body.scope_kind, scope_ref=ref,
                    matter_ref=body.matter_ref, placed_by=ctx.actor, placed_at=ctx.now)
    ctx.session.add(h)
    ctx.session.flush()
    return legal_hold_view(h)


@router.post("/legal-holds/{hold_id}/release")
def release_legal_hold(hold_id: str, body: LegalHoldReleaseIn, ctx: CtxDep) -> dict:
    h = ctx.session.get(M.LegalHold, hold_id)
    if h is None or h.tenant_id != ctx.tenant:
        raise DomainError(ProblemCode.NOT_FOUND, "legal hold not found")
    ctx.authorize("legalhold.release", None, PM.PRIVACY,
                  details={"hold_id": hold_id, "release_ref": body.release_ref, "rationale": body.rationale})
    if h.released_at is not None:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "this hold was already released")
    h.released_by, h.released_at, h.release_ref = ctx.actor, ctx.now, body.release_ref
    ctx.session.flush()
    return legal_hold_view(h)


@router.get("/system/human-gates")
def human_gates(ctx: CtxDep) -> dict:
    """The eighteen human gates. Every status is open. This route does not sign a gate."""
    from homereach.domain.gates import view

    ctx.authorize("workspace.read", None, PM.OPERATIONS)
    return view()


@router.get("/system/open-work")
def open_work(ctx: CtxDep) -> dict:
    """The ten roadmap rows that had no implementation. Every status is open. This route does not close one."""
    from homereach.domain.openwork import view
    from homereach.infra.plan import view as plan_view
    from homereach.integration.messages import ingest

    ctx.authorize("workspace.read", None, PM.OPERATIONS)
    body = view()
    body["plan"] = plan_view()
    sample = ingest("MSH|^~\\&|SEND|FAC|RECV|FAC|20261027||ADT^A01|1|P|2.5")
    body["sample_refusal"] = {"code": sample.code, "family": sample.family, "parsed": sample.parsed}
    return body


@router.get("/system/decision-packets")
def decision_packets(ctx: CtxDep) -> dict:
    """The eight decisions to start. Every status is open. This route does not perform one."""
    from homereach.domain.packets import view

    ctx.authorize("workspace.read", None, PM.OPERATIONS)
    return view()


@router.get("/system/recovery-epoch")
def get_recovery_epoch(ctx: CtxDep) -> dict:
    """Current fencing epoch. `stored` is authoritative; `configured_floor` can only raise the effective value."""
    ctx.authorize("admin.recovery_epoch_read", None, PM.ADMIN)
    st = epoch.check(ctx.app_state, epoch.stored_epoch(ctx.session))
    return {"epoch": max(st.stored, st.floor), "stored": st.stored, "configured_floor": st.floor, "behind": st.behind}


@router.post("/system/recovery-epoch/advance")
def advance_recovery_epoch(body: AdvanceEpochIn, ctx: CtxDep) -> dict:
    """Run once after every restore, before workers start. Moves the epoch to one above the highest epoch known (the stored value,
    the configured floor, or anything this instance has seen), which kills older job claims. After an ordinary advance that is one
    step. `expected_epoch` must match the stored value, so a retry or a second operator cannot advance twice."""
    ctx.authorize("admin.recovery_epoch_advance", None, PM.ADMIN,
                  details={"expected_epoch": body.expected_epoch, "rationale": body.rationale})
    app = ctx.app_state
    known = max(app.settings.recovery_epoch, getattr(app, "epoch_seen", 0), epoch.read_high_water(app.settings.epoch_seen_file))
    new = epoch.advance_epoch(ctx.session, body.expected_epoch, ctx.actor, ctx.now, known)
    app.epoch_seen = max(known, new)
    epoch.write_high_water(app.settings.epoch_seen_file, app.epoch_seen)
    floor = app.settings.recovery_epoch
    return {"epoch": max(new, floor), "stored": new, "configured_floor": floor, "behind": False}


# ---- referrals -----------------------------------------------------------------------------------
@router.get("/referrals")
def list_referrals(ctx: CtxDep, cursor: str | None = None, limit: int = Query(25, ge=1, le=100), state: str | None = None) -> dict:
    ctx.authorize("referral.list", None, PM.OPERATIONS)
    q = select(M.Referral).where(M.Referral.tenant_id == ctx.tenant)
    if state:
        q = q.where(M.Referral.state == state)
    page, nxt = _keyset_page(ctx, q, cursor, limit)
    return {"items": [referral_view(r, ctx.now) for r in page], "next_cursor": nxt}  # list view: never scores


@router.get("/referrals/{referral_id}")
def get_referral(referral_id: str, ctx: CtxDep) -> dict:
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("referral.read", svc.referral_resource(ref), PM.TREATMENT)
    verifs = svc.domain_verifications(ctx.session, ref.id)
    res = svc.readiness_for(ctx.session, ref, ctx.now)
    return {**referral_view(ref, ctx.now, detail=True, blocked=_blocked(ctx, ref)),
            "verifications": [{"kind": v.kind, "effective_from": v.effective_from.isoformat(),
                               "expires_at": v.expires_at.isoformat() if v.expires_at else None} for v in verifs],
            "readiness": {"ready": res.ready, "missing": list(res.missing), "expired": list(res.expired),
                          "next_expiry": res.next_expiry.isoformat() if res.next_expiry else None}}


@router.post("/referrals/{referral_id}/verifications", status_code=201)
def add_verification(referral_id: str, body: VerificationIn, ctx: CtxDep) -> dict:
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("referral.verify", svc.referral_resource(ref), PM.TREATMENT, details={"verification_kind": body.kind})
    svc.add_verification(ctx.session, ref, kind=body.kind, effective_from=body.effective_from, expires_at=body.expires_at,
                         source_ref=body.source_ref, rationale=body.rationale, actor=ctx.actor,
                         role=ctx.role_for({R.COORDINATOR}), now=ctx.now, correlation_id=ctx.correlation_id)
    return referral_view(ref, ctx.now, detail=True)


@router.post("/referrals/{referral_id}/holds", status_code=201)
def place_hold(referral_id: str, body: HoldIn, ctx: CtxDep) -> dict:
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("referral.hold", svc.referral_resource(ref), PM.TREATMENT)
    if ref.version != body.expected_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "referral changed; refresh and review", {"current_version": ref.version})
    svc.transition_referral(ctx.session, ref, "place_hold", ctx.role_for({R.COORDINATOR, R.SCHEDULER, R.CLINICAL_REVIEWER}),
                            ctx.actor, ctx.now, body.rationale, {"hold_reason": body.hold_reason}, ctx.correlation_id)
    return referral_view(ref, ctx.now, detail=True)


@router.post("/referrals/{referral_id}/resume")
def resume_referral(referral_id: str, body: ResumeIn, ctx: CtxDep) -> dict:
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("referral.resume", svc.referral_resource(ref), PM.TREATMENT)
    if ref.version != body.expected_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "referral changed; refresh and review", {"current_version": ref.version})
    svc.transition_referral(ctx.session, ref, "resume", ctx.role_for({R.COORDINATOR, R.SCHEDULER, R.CLINICAL_REVIEWER}),
                            ctx.actor, ctx.now, body.rationale, {"resume_reason": body.resume_reason}, ctx.correlation_id)
    return referral_view(ref, ctx.now, detail=True)


@router.post("/referrals/{referral_id}/clinical-review")
def flag_clinical_review(referral_id: str, body: FlagReviewIn, ctx: CtxDep) -> dict:
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("referral.flag_review", svc.referral_resource(ref), PM.TREATMENT)
    if ref.version != body.expected_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "referral changed; refresh and review", {"current_version": ref.version})
    svc.transition_referral(ctx.session, ref, "flag_clinical_review",
                            ctx.role_for({R.COORDINATOR, R.SCHEDULER, R.CLINICAL_REVIEWER}),
                            ctx.actor, ctx.now, body.rationale, {"trigger": body.trigger}, ctx.correlation_id)
    return referral_view(ref, ctx.now, detail=True)


@router.post("/referrals/{referral_id}/clinical-clearance")
def clinical_clear(referral_id: str, body: ClinicalClearIn, ctx: CtxDep) -> dict:
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("referral.clinical_clear", svc.referral_resource(ref), PM.TREATMENT)
    if ref.version != body.expected_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "referral changed; refresh and review", {"current_version": ref.version})
    svc.transition_referral(ctx.session, ref, "clinical_clear", R.CLINICAL_REVIEWER, ctx.actor, ctx.now, body.rationale,
                            {"disposition": body.disposition, "reviewer_id": body.reviewer_id, "evidence_ref": body.evidence_ref},
                            ctx.correlation_id)
    return referral_view(ref, ctx.now, detail=True)


@router.get("/referrals/{referral_id}/appointments")
def list_referral_appointments(referral_id: str, ctx: CtxDep) -> dict:
    """Appointments stored for this referral. A pending reservation is not a confirmed visit. No score."""
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("referral.read", svc.referral_resource(ref), PM.TREATMENT)
    rows = list(ctx.session.execute(
        select(M.Appointment).where(M.Appointment.tenant_id == ctx.tenant, M.Appointment.referral_id == ref.id)
        .order_by(M.Appointment.start, M.Appointment.id)
    ).scalars())
    return {"items": [appointment_view(a) for a in rows]}


@router.get("/referrals/{referral_id}/history")
def referral_history(referral_id: str, ctx: CtxDep) -> dict:
    """State changes for this referral, oldest first. The rationale and the evidence are not included."""
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("referral.read", svc.referral_resource(ref), PM.TREATMENT)
    rows = list(ctx.session.execute(
        select(M.StateEventRow).where(
            M.StateEventRow.tenant_id == ctx.tenant, M.StateEventRow.machine == "referral", M.StateEventRow.entity_id == ref.id,
        ).order_by(M.StateEventRow.seq)
    ).scalars())
    return {"items": [
        {"seq": e.seq, "at": e.at.isoformat(), "from_state": e.from_state, "to_state": e.to_state, "command": e.command, "actor": e.actor}
        for e in rows
    ]}


@router.get("/referrals/{referral_id}/slots")
def get_slots(referral_id: str, ctx: CtxDep) -> dict:
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("slots.read", svc.referral_resource(ref), PM.TREATMENT)
    return _slots_payload(ctx, ref, 50)


def _slots_payload(ctx: Ctx, ref: M.Referral, limit: int) -> dict:
    result = svc.feasible_slots(ctx.session, ref)
    slots = result.slots[:limit]
    return {
        "referral_id": ref.id, "referral_version": ref.version, "label": "proposals, not reservations",
        "timezone": "America/New_York", "ready": ref.state == "ready",
        "travel": {"version": slots[0].travel_version if slots else "fixed-buffer-v1", "degraded": True},
        "slots": [{"clinician_id": s.clinician_id, "start": s.interval.start.isoformat(), "end": s.interval.end.isoformat(),
                   "interpreter_pool": s.interpreter_pool} for s in slots],
        "blocked_reasons": result.blocked, "explanation": list(result.explanation),
    }


@router.post("/schedule-proposals")
def create_proposals(body: ProposalIn, ctx: CtxDep) -> dict:
    ref = svc.get_referral(ctx.session, ctx.tenant, body.referral_id)
    ctx.authorize("proposal.create", svc.referral_resource(ref), PM.TREATMENT)
    payload = _slots_payload(ctx, ref, body.limit)
    for s in payload["slots"]:
        s["proposal_id"] = hashlib.sha256(f"{ref.id}|{ref.version}|{s['clinician_id']}|{s['start']}".encode()).hexdigest()[:20]
        s["expected_referral_version"] = ref.version
    return payload


# ---- appointments --------------------------------------------------------------------------------
@router.post("/appointments", status_code=202)
def book(body: BookIn, ctx: CtxDep, response: Response, idempotency_key: Annotated[str | None, Header()] = None) -> dict:
    ref = svc.get_referral(ctx.session, ctx.tenant, body.referral_id)
    ctx.authorize("appointment.book", svc.referral_resource(ref), PM.TREATMENT)
    ctx.rate_limit("commands", ctx.app_state.settings.command_rate_per_minute)

    def run() -> tuple[int, dict]:
        appt = svc.book_appointment(
            ctx.session, tenant_id=ctx.tenant, referral_id=body.referral_id, clinician_id=body.clinician_id, start=body.start,
            expected_referral_version=body.expected_referral_version, actor=ctx.actor, role=ctx.role_for({R.COORDINATOR, R.SCHEDULER}),
            rationale=body.rationale, now=ctx.now, correlation_id=ctx.correlation_id)
        job = ctx.session.execute(select(M.OutboxEvent).where(
            M.OutboxEvent.tenant_id == ctx.tenant, M.OutboxEvent.idempotency_key == f"book:{appt.id}:1")).scalars().one()
        return 202, {"appointment": appointment_view(appt), "job": {"id": job.id, "status": job.status},
                     "message": "Pending external reservation; not confirmed until the authoritative scheduler acknowledges."}

    status, payload = ctx.run_idempotent(idempotency_key, "POST /appointments", body.model_dump(mode="json"), run)
    response.status_code = status
    response.headers["Location"] = f"/api/v1/jobs/{payload['job']['id']}"
    return payload


@router.get("/appointments/{appointment_id}")
def get_appointment(appointment_id: str, ctx: CtxDep) -> dict:
    appt = svc.get_appointment(ctx.session, ctx.tenant, appointment_id)
    ctx.authorize("referral.read", svc.appointment_resource(ctx.session, appt), PM.TREATMENT)
    return appointment_view(appt)


@router.post("/appointments/{appointment_id}/cancel")
def cancel(appointment_id: str, body: CancelIn, ctx: CtxDep, idempotency_key: Annotated[str | None, Header()] = None) -> dict:
    appt = svc.get_appointment(ctx.session, ctx.tenant, appointment_id)
    ctx.authorize("appointment.cancel", svc.appointment_resource(ctx.session, appt), PM.OPERATIONS)
    ctx.rate_limit("commands", ctx.app_state.settings.command_rate_per_minute)

    def run() -> tuple[int, dict]:
        if appt.version != body.expected_version:
            raise DomainError(ProblemCode.VERSION_CONFLICT, "appointment changed; refresh and review",
                              {"current_version": appt.version})
        prior = svc.get_referral(ctx.session, ctx.tenant, appt.referral_id).state
        svc.cancel_appointment(ctx.session, appt, category=body.category, role=ctx.role_for({R.COORDINATOR, R.SCHEDULER}),
                               actor=ctx.actor, now=ctx.now, rationale=body.rationale, correlation_id=ctx.correlation_id)
        reopened = prior == "scheduled" and svc.get_referral(ctx.session, ctx.tenant, appt.referral_id).state == "ready"
        message = "Cancellation recorded; capacity is released only after source reconciliation."
        if reopened:
            message += " The referral is ready to schedule again."
        return 200, {"appointment": appointment_view(appt), "referral_reopened": reopened, "message": message}

    _, payload = ctx.run_idempotent(idempotency_key, f"POST /appointments/{appointment_id}/cancel", body.model_dump(mode="json"), run)
    return payload


@router.post("/appointments/{appointment_id}/reschedule")
def reschedule(appointment_id: str, body: RescheduleIn, ctx: CtxDep, idempotency_key: Annotated[str | None, Header()] = None) -> dict:
    """Replaces a source-confirmed visit with a pending reservation. Does not close the referral and does not record completed care."""
    appt = svc.get_appointment(ctx.session, ctx.tenant, appointment_id)
    ctx.authorize("appointment.reschedule", svc.appointment_resource(ctx.session, appt), PM.OPERATIONS)
    ctx.rate_limit("commands", ctx.app_state.settings.command_rate_per_minute)

    def run() -> tuple[int, dict]:
        if appt.version != body.expected_version:
            raise DomainError(ProblemCode.VERSION_CONFLICT, "appointment changed; refresh and review",
                              {"current_version": appt.version})
        old, replacement = svc.reschedule_appointment(
            ctx.session, appt, clinician_id=body.clinician_id, start=body.start,
            expected_referral_version=body.expected_referral_version,
            role=ctx.role_for({R.COORDINATOR, R.SCHEDULER}), actor=ctx.actor, now=ctx.now,
            rationale=body.rationale, correlation_id=ctx.correlation_id)
        return 200, {
            "appointment": appointment_view(old),
            "replacement": appointment_view(replacement),
            "message": "The previous visit is rescheduled. The replacement is a pending reservation, not a confirmed visit. "
                       "Capacity for the previous visit is released only after source reconciliation. "
                       "Completed care was not recorded. The referral was not closed.",
        }

    _, payload = ctx.run_idempotent(idempotency_key, f"POST /appointments/{appointment_id}/reschedule",
                                    body.model_dump(mode="json"), run)
    return payload


@router.post("/visits/{appointment_id}/check-ins", status_code=201)
def check_in(appointment_id: str, body: CheckInIn, ctx: CtxDep) -> dict:
    appt = svc.get_appointment(ctx.session, ctx.tenant, appointment_id)
    action = "appointment.check_in" if body.kind == "check_in" else "appointment.check_out"
    if body.kind not in ("check_in", "check_out"):
        raise DomainError(ProblemCode.VALIDATION_ERROR, "kind must be check_in or check_out")
    ctx.authorize(action, svc.appointment_resource(ctx.session, appt), PM.TREATMENT)
    evidence = ({"checkin_time": body.occurred_at.isoformat(), "location_ref": body.location_ref} if body.kind == "check_in"
                else {"checkout_time": body.occurred_at.isoformat()})
    svc.apply_appointment_command(ctx.session, appt, body.kind, R.FIELD_CLINICIAN, ctx.actor, ctx.now,
                                  f"clinician {body.kind.replace('_', ' ')}", evidence, ctx.correlation_id)
    return appointment_view(appt)


@router.post("/visits/{appointment_id}/complete")
def complete_visit(appointment_id: str, body: CompleteVisitIn, ctx: CtxDep) -> dict:
    """Records authenticated documentation for a visit. Does not close the referral. Only from documentation pending."""
    appt = svc.get_appointment(ctx.session, ctx.tenant, appointment_id)
    ctx.authorize("appointment.complete", svc.appointment_resource(ctx.session, appt), PM.TREATMENT)
    if appt.version != body.expected_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "appointment changed; refresh and review",
                          {"current_version": appt.version})
    svc.apply_appointment_command(
        ctx.session, appt, "complete", ctx.role_for({R.FIELD_CLINICIAN, R.CLINICAL_REVIEWER}), ctx.actor, ctx.now,
        body.rationale, {"encounter_reference": body.encounter_reference, "authenticated_evidence": body.authenticated_evidence},
        ctx.correlation_id)
    return appointment_view(appt)


@router.post("/visits/{appointment_id}/no-show")
def mark_no_show(appointment_id: str, body: NoShowIn, ctx: CtxDep) -> dict:
    """Records that the patient was not present. Does not close the referral and does not record completed care.
    Only from a source-confirmed appointment. A scheduled referral with no other open visit returns to ready, so it can be booked again."""
    appt = svc.get_appointment(ctx.session, ctx.tenant, appointment_id)
    ctx.authorize("appointment.no_show", svc.appointment_resource(ctx.session, appt), PM.TREATMENT)
    if appt.version != body.expected_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "appointment changed; refresh and review",
                          {"current_version": appt.version})
    svc.apply_appointment_command(
        ctx.session, appt, "mark_no_show", ctx.role_for({R.FIELD_CLINICIAN, R.SCHEDULER}), ctx.actor, ctx.now,
        body.rationale, {"attempt_log": body.attempt_log}, ctx.correlation_id)
    return appointment_view(appt)


@router.post("/visits/{appointment_id}/service-incomplete")
def mark_service_incomplete(appointment_id: str, body: IncompleteServiceIn, ctx: CtxDep) -> dict:
    """Records that the visit happened and the service was not completed. Not a no-show and not completed care.
    Only from documentation pending. A scheduled referral with no other open visit returns to ready, so it can be booked again."""
    appt = svc.get_appointment(ctx.session, ctx.tenant, appointment_id)
    ctx.authorize("appointment.service_incomplete", svc.appointment_resource(ctx.session, appt), PM.TREATMENT)
    if appt.version != body.expected_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "appointment changed; refresh and review",
                          {"current_version": appt.version})
    if appt.state != "documentation_pending":
        raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "the service accepts this only from documentation pending",
                          {"state": appt.state})
    svc.apply_appointment_command(
        ctx.session, appt, "mark_service_incomplete", ctx.role_for({R.FIELD_CLINICIAN, R.CLINICAL_REVIEWER}), ctx.actor, ctx.now,
        body.rationale, {"reason": body.reason}, ctx.correlation_id)
    return appointment_view(appt)


# ---- offline --------------------------------------------------------------------------------------
def _sign_lease(key: bytes | KeyRing, user: str, device: str, issued: datetime, expires: datetime, av: int) -> str:
    ring = as_ring(key, "lease")
    fields: dict[str, Any] = {"u": user, "d": device, "i": issued.isoformat(), "e": expires.isoformat(), "a": av}
    if ring.active_id:  # the key id is inside the signed body; absent for the single unnamed key
        fields["k"] = ring.active_id
    body = json.dumps(fields, sort_keys=True)
    return body.encode().hex() + "." + ring.mac(ring.active_id, body.encode())


def _read_lease(key: bytes | KeyRing, token: str) -> OFF.AuthorizationLease:
    try:
        raw_hex, sig = token.split(".")
        raw = bytes.fromhex(raw_hex)
        d = json.loads(raw)
        kid = d.get("k", "")  # read before the signature check only to pick the key; the body is not trusted until it verifies
        if not isinstance(kid, str) or not as_ring(key, "lease").verify(kid, raw, sig):
            raise ValueError
        return OFF.AuthorizationLease(d["u"], d["d"], datetime.fromisoformat(d["i"]), datetime.fromisoformat(d["e"]), d["a"])
    except (ValueError, KeyError, AttributeError, TypeError):
        raise DomainError(ProblemCode.LEASE_EXPIRED, "authorization lease invalid; reauthenticate") from None


@router.post("/offline/leases", status_code=201)
def issue_lease(body: LeaseIn, ctx: CtxDep) -> dict:
    ctx.authorize("offline.sync", None, PM.TREATMENT)
    lease = OFF.issue_lease(ctx.actor, body.device_id, ctx.now, 1, body.shift_end)
    token = _sign_lease(ctx.app_state.keys["lease"], lease.user_id, lease.device_id, lease.issued_at, lease.expires_at, 1)
    return {"lease_token": token, "expires_at": lease.expires_at.isoformat(), "allowed_actions": sorted(OFF.OFFLINE_ALLOWED),
            "denied_actions": sorted(OFF.OFFLINE_DENIED), "cache_policy": "minimum fields for today's visits; encrypted; purge at shift end"}


SCHEDULE_FIELDS = ("appointment_id", "referral_id", "start", "end", "state", "assignment_version")


@router.get("/offline/schedule")
def offline_schedule(ctx: CtxDep, hours: int = Query(18, ge=1, le=24)) -> dict:
    """The caller's own visits for the shift, with the fewest fields the screen needs (`SCHEDULE_FIELDS`: no patient name, address,
    contact or clinical content). For caching on the device under a lease. Only visits that can still be acted on offline."""
    ctx.authorize("offline.sync", None, PM.TREATMENT)
    mine = select(M.Clinician.id).where(M.Clinician.tenant_id == ctx.tenant, M.Clinician.user_subject == ctx.actor)
    appts = ctx.session.execute(select(M.Appointment).where(
        M.Appointment.tenant_id == ctx.tenant, M.Appointment.clinician_id.in_(mine),
        or_(and_(M.Appointment.state.in_(("source_confirmed", "checked_in")), M.Appointment.start >= ctx.now - timedelta(hours=6)),
            # Still on site: the clinician must be able to check out, however long ago it began and even while the visit is disputed.
            and_(M.Appointment.state.in_(("checked_in", "unresolved")), M.Appointment.clinician_on_site)),
        M.Appointment.start <= ctx.now + timedelta(hours=hours))
        .order_by(M.Appointment.start)).scalars().all()
    return {"generated_at": ctx.now.isoformat(), "fields": list(SCHEDULE_FIELDS),
            "visits": [{"appointment_id": a.id, "referral_id": a.referral_id, "start": a.start.isoformat(), "end": a.end.isoformat(),
                        "state": a.state, "assignment_version": 1} for a in appts]}


def _note_text(e: QueuedIn) -> str | None:
    return str(e.payload.get("text") or "").strip() if e.action == "visit_note" else None


def _stored_events(ctx: Ctx, events: list[QueuedIn]) -> tuple[frozenset[str], frozenset[str]]:
    """Which of these event ids this person already sent: with the same content (a resend), and with different content."""
    rows = {r.client_event_id: r for r in ctx.session.execute(select(M.OfflineEvent).where(
        M.OfflineEvent.tenant_id == ctx.tenant, M.OfflineEvent.subject == ctx.actor,
        M.OfflineEvent.client_event_id.in_({e.client_event_id for e in events}))).scalars()}
    reused = {e.client_event_id for e in events if (r := rows.get(e.client_event_id)) is not None
              and (r.action, r.appointment_id, r.occurred_at, r.note) != (e.action, e.appointment_id, e.occurred_at, _note_text(e))}
    return frozenset(rows.keys() - reused), frozenset(reused)


@router.get("/visits/{appointment_id}/notes")
def list_visit_notes(appointment_id: str, ctx: CtxDep) -> dict:
    """The notes a clinician recorded on their device for this visit, oldest first. Reading them is audited like the referral. A note
    is what the clinician reported; it is not the authenticated documentation of the visit."""
    appt = svc.get_appointment(ctx.session, ctx.tenant, appointment_id)
    ctx.authorize("referral.read", svc.appointment_resource(ctx.session, appt), PM.TREATMENT)
    rows = ctx.session.execute(select(M.OfflineEvent).where(
        M.OfflineEvent.tenant_id == ctx.tenant, M.OfflineEvent.appointment_id == appt.id, M.OfflineEvent.action == "visit_note")
        .order_by(M.OfflineEvent.occurred_at, M.OfflineEvent.client_event_id)).scalars().all()
    return {"items": [{"occurred_at": r.occurred_at.isoformat(), "recorded_at": r.recorded_at.isoformat(), "by": r.subject,
                       "text": r.note or ""} for r in rows]}


@router.post("/offline-sync")
def offline_sync(body: SyncIn, ctx: CtxDep) -> dict:
    ctx.authorize("offline.sync", None, PM.TREATMENT)
    lease = _read_lease(ctx.app_state.keys["lease"], body.lease_token)
    server: dict[str, OFF.ServerAppointmentView] = {}
    for e in body.events:
        a = ctx.session.get(M.Appointment, e.appointment_id)
        if a is not None and a.tenant_id == ctx.tenant:
            clin = ctx.session.get(M.Clinician, a.clinician_id)
            server[a.id] = OFF.ServerAppointmentView(a.state, clin.user_subject if clin else "", 1, a.version, a.clinician_on_site)
    seen, reused = _stored_events(ctx, body.events)
    queued = [OFF.QueuedEvent(e.client_event_id, e.action, e.appointment_id, e.occurred_at, ctx.actor, body.device_id,
                              e.payload, e.base_assignment_version) for e in body.events]
    revoked = frozenset({ctx.actor}) if ctx.principal.session_revoked else frozenset()
    results = OFF.sync_queue(queued, server, lease, ctx.now, revoked_users=revoked, seen_event_ids=seen, reused_event_ids=reused)
    applied_ids: set[str] = set(seen)  # stored and applied when they first arrived
    pairs = sorted(zip(results, body.events, strict=True), key=lambda p: p[1].occurred_at)
    for r, e in pairs:  # apply in device order so check_in precedes check_out
        if r.status != "accepted_unverified" or r.client_event_id in applied_ids:
            continue
        ctx.session.add(M.OfflineEvent(
            tenant_id=ctx.tenant, subject=ctx.actor, client_event_id=e.client_event_id, device_id=body.device_id, action=e.action,
            appointment_id=e.appointment_id, occurred_at=e.occurred_at, recorded_at=ctx.now, note=_note_text(e)))
        applied_ids.add(r.client_event_id)
        if e.action in ("check_in", "check_out"):
            appt = ctx.session.get(M.Appointment, e.appointment_id)
            evidence = ({"checkin_time": e.occurred_at.isoformat(), "location_ref": "offline-queue"} if e.action == "check_in"
                        else {"checkout_time": e.occurred_at.isoformat()})
            svc.apply_appointment_command(ctx.session, appt, e.action, R.FIELD_CLINICIAN, ctx.actor, ctx.now,
                                          "applied from offline queue after server validation", {**evidence, "source": "offline_queue"},
                                          ctx.correlation_id)
    out = [{"client_event_id": r.client_event_id, "status": r.status, "code": r.code.value if r.code else None,
            "detail": r.detail, "occurred_at": r.occurred_at.isoformat(), "requires_reauth": r.requires_reauth,
            "applied": r.client_event_id in applied_ids} for r in results]
    return {"results": out, "policy": "server state is authoritative; client-wins is never used"}


# ---- jobs / privacy / exports ----------------------------------------------------------------------
@router.get("/jobs/{job_id}")
def get_job(job_id: str, ctx: CtxDep) -> dict:
    job = ctx.session.get(M.OutboxEvent, job_id)
    if job is None or job.tenant_id != ctx.tenant:
        raise DomainError(ProblemCode.NOT_FOUND, "job not found")
    ctx.authorize("workspace.read", None, PM.OPERATIONS)
    return {"id": job.id, "topic": job.topic, "status": job.status, "attempts": job.attempts,
            "created_at": job.created_at.isoformat(), "correlation_id": job.correlation_id}


@router.get("/patients/{patient_ref}/disclosures")
def disclosures(patient_ref: str, ctx: CtxDep, cursor: str | None = None,
                limit: int = Query(LIST_PAGE_DEFAULT, ge=1, le=LIST_PAGE_MAX)) -> dict:
    """Oldest first. The list is only complete when `next_cursor` is null; follow it until it is. `recorded` and `not_recorded` say what
    the log covers: an empty list does not show that nothing was disclosed."""
    ctx.authorize("disclosures.read", None, PM.PRIVACY, details={"patient_ref": patient_ref})
    mine = and_(M.AccessDisclosureLog.tenant_id == ctx.tenant, M.AccessDisclosureLog.patient_ref == patient_ref)
    rows, nxt = _keyset(ctx, select(M.AccessDisclosureLog).where(mine), (M.AccessDisclosureLog.at, M.AccessDisclosureLog.id), mine,
                        cursor, limit)
    return {"patient_ref": patient_ref, "items": [{"disclosed_to": r.disclosed_to, "purpose": r.purpose, "at": r.at.isoformat(),
                                                    "by": r.by} for r in rows], "next_cursor": nxt,
            "recorded": list(DL.RECORDED), "not_recorded": list(DL.NOT_RECORDED)}


@router.get("/export/downtime-schedule")
def downtime_schedule(ctx: CtxDep, hours: int = Query(36, ge=1, le=72)) -> dict:
    ctx.authorize("export.downtime_schedule", None, PM.OPERATIONS)
    end = ctx.now + timedelta(hours=hours)
    appts = ctx.session.execute(select(M.Appointment).where(
        M.Appointment.tenant_id == ctx.tenant, M.Appointment.state.in_(("reservation_pending", "source_confirmed")),
        M.Appointment.start >= ctx.now, M.Appointment.start <= end).order_by(M.Appointment.start)).scalars().all()
    rows = [{"time_local": a.start.astimezone(NY).strftime("%a %b %d %H:%M %Z"), "clinician_id": a.clinician_id,
             "referral_id": a.referral_id, "state": a.state, "appointment_id": a.id} for a in appts]
    patients = ctx.session.execute(select(M.Referral.patient_ref).where(
        M.Referral.tenant_id == ctx.tenant, M.Referral.id.in_({a.referral_id for a in appts}))).scalars()
    DL.record_patients(ctx.session, patients, tenant_id=ctx.tenant, disclosed_to=DL.DOWNTIME_EXPORT, purpose=PM.OPERATIONS,
                       by=ctx.actor, at=ctx.now)
    printable = "\n".join(f"{r['time_local']} | {r['clinician_id']} | {r['referral_id']} | {r['state']}" for r in rows)
    return {"generated_at": ctx.now.isoformat(), "timezone": "America/New_York", "rows": rows, "printable": printable,
            "fallback": "Use phone/paper check-in and cancellation; back-enter via offline sync after recovery.",
            "access": "access-controlled export; every download is audited"}


# ---- referral closure, identity review, reconciliation ---------------------------------------------
class CloseIn(Strict):
    closure_reason: str = Field(min_length=1, max_length=200)
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int


class CompletionIn(Strict):
    encounter_reference: str = Field(min_length=1, max_length=128)
    authenticated_evidence: str = Field(min_length=1, max_length=128)
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int


class IdentityDecisionIn(Strict):
    decision: str
    rationale: str = Field(min_length=1, max_length=500)


class ResolveIn(Strict):
    resolution: str  # confirm | cancel
    resolution_ref: str = Field(min_length=1, max_length=128)
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int


class OutcomeIn(Strict):
    command: str
    rationale: str = Field(min_length=1, max_length=500)
    expected_version: int
    encounter_reference: str | None = Field(default=None, max_length=128)
    authenticated_evidence: str | None = Field(default=None, max_length=128)
    source_ref: str | None = Field(default=None, max_length=128)
    cause: str | None = Field(default=None, max_length=500)


@router.post("/referrals/{referral_id}/close")
def close_referral(referral_id: str, body: CloseIn, ctx: CtxDep) -> dict:
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("referral.close", svc.referral_resource(ref), PM.TREATMENT)
    if ref.version != body.expected_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "referral changed; refresh and review", {"current_version": ref.version})
    active = ctx.session.execute(select(M.Appointment.id).where(
        M.Appointment.referral_id == ref.id, M.Appointment.state.in_(M.ACTIVE_APPT_STATES))).first()
    if active:
        raise DomainError(ProblemCode.ILLEGAL_TRANSITION,
                          "an active or unresolved appointment exists; cancel or resolve it before closing the referral")
    svc.transition_referral(ctx.session, ref, "close", ctx.role_for({R.COORDINATOR, R.SCHEDULER}), ctx.actor, ctx.now,
                            body.rationale, {"closure_reason": body.closure_reason}, ctx.correlation_id)
    return referral_view(ref, ctx.now, detail=True)


@router.post("/referrals/{referral_id}/completion")
def record_completion(referral_id: str, body: CompletionIn, ctx: CtxDep) -> dict:
    """Records completed care on a scheduled referral. Not a closure for a decline or a withdrawn order."""
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("referral.record_completion", svc.referral_resource(ref), PM.TREATMENT)
    if ref.version != body.expected_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "referral changed; refresh and review", {"current_version": ref.version})
    if ref.state != "scheduled":
        raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "the service accepts this only from scheduled", {"state": ref.state})
    svc.transition_referral(
        ctx.session, ref, "record_completion", ctx.role_for({R.FIELD_CLINICIAN, R.CLINICAL_REVIEWER}), ctx.actor, ctx.now,
        body.rationale, {"encounter_reference": body.encounter_reference, "authenticated_evidence": body.authenticated_evidence},
        ctx.correlation_id)
    return referral_view(ref, ctx.now, detail=True)


@router.get("/identity-reviews")
def list_identity_reviews(ctx: CtxDep, cursor: str | None = None,
                          limit: int = Query(LIST_PAGE_DEFAULT, ge=1, le=LIST_PAGE_MAX)) -> dict:
    """The pending reviews, oldest first. `next_cursor` is null on the last page."""
    ctx.authorize("identity.list", None, PM.OPERATIONS)
    q = select(M.IdentityReview).where(M.IdentityReview.tenant_id == ctx.tenant, M.IdentityReview.status == "pending")
    rows, nxt = _keyset(ctx, q, (M.IdentityReview.created_at, M.IdentityReview.id), M.IdentityReview.tenant_id == ctx.tenant, cursor, limit)
    return {"items": [{"id": r.id, "referral_id": r.referral_id, "reason": r.reason, "status": r.status,
                       "created_at": r.created_at.isoformat(),
                       "guidance": "Never merge on a guess: link only with evidence the records are the same person."}
                      for r in rows], "next_cursor": nxt}


@router.post("/identity-reviews/{review_id}/decision")
def decide_identity(review_id: str, body: IdentityDecisionIn, ctx: CtxDep) -> dict:
    from homereach.integration.ingest import decide_identity_review
    review = ctx.session.get(M.IdentityReview, review_id)
    if review is None or review.tenant_id != ctx.tenant:
        raise DomainError(ProblemCode.NOT_FOUND, "identity review not found")
    ref = svc.get_referral(ctx.session, ctx.tenant, review.referral_id)
    ctx.authorize("identity.review", svc.referral_resource(ref), PM.TREATMENT)
    ctx.rate_limit("commands", ctx.app_state.settings.command_rate_per_minute)
    moved = decide_identity_review(ctx.session, review, body.decision, ctx.actor, ctx.role_for({R.COORDINATOR}), ctx.now,
                                   body.rationale, ctx.correlation_id)
    if moved:  # a legal hold and a disclosure entry now name another patient reference; the chain says who caused that
        ctx.app_state.audit_sink.append(
            ctx.session, kind="decision", actor=ctx.actor, tenant=ctx.tenant, action="identity.review", purpose=PM.TREATMENT,
            result="linked", correlation_id=ctx.correlation_id, object=f"identity_review:{review.id}", details=moved)
    return {"id": review.id, "status": review.status, "referral": referral_view(ref, ctx.now)}


@router.get("/reconciliation/report")
def reconciliation_report(ctx: CtxDep) -> dict:
    from homereach.integration.reports import counts_report
    ctx.authorize("reconciliation.report", None, PM.OPERATIONS)
    return counts_report(ctx.session, ctx.tenant, ctx.now)


@router.post("/appointments/{appointment_id}/resolve")
def resolve_exception(appointment_id: str, body: ResolveIn, ctx: CtxDep) -> dict:
    appt = svc.get_appointment(ctx.session, ctx.tenant, appointment_id)
    ctx.authorize("reconciliation.resolve", svc.appointment_resource(ctx.session, appt), PM.OPERATIONS)
    ctx.rate_limit("commands", ctx.app_state.settings.command_rate_per_minute)
    if appt.version != body.expected_version:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "appointment changed; refresh and review", {"current_version": appt.version})
    prior = svc.get_referral(ctx.session, ctx.tenant, appt.referral_id).state
    finding = ctx.session.execute(select(M.ReconciliationFinding).where(M.ReconciliationFinding.appointment_id == appt.id)
                                  .order_by(M.ReconciliationFinding.created_at.desc(), M.ReconciliationFinding.id.desc())
                                  .limit(1)).scalars().first()
    kind = finding.kind if finding else "no_finding"
    detail = finding.detail if finding else {}
    svc.resolve_appointment(ctx.session, appt, resolution=body.resolution, finding_kind=kind,
                            external_id=detail.get("external_id"), source_version=detail.get("source_version"),
                            resolution_ref=body.resolution_ref, actor=ctx.actor, role=R.RECONCILIATION_OWNER, now=ctx.now,
                            rationale=body.rationale, correlation_id=ctx.correlation_id)
    reopened = prior == "scheduled" and svc.get_referral(ctx.session, ctx.tenant, appt.referral_id).state == "ready"
    message = "Exception resolved by the reconciliation owner; evidence retained."
    if reopened:
        message += " The referral is ready to schedule again."
    return {"appointment": appointment_view(appt), "referral_reopened": reopened, "message": message}


@router.get("/appointments/{appointment_id}/outcome")
def get_outcome(appointment_id: str, ctx: CtxDep) -> dict:
    """The reconciled outcome. No record is open. This route does not record one, and a score cannot."""
    from homereach.persistence.outcome import view

    appt = svc.get_appointment(ctx.session, ctx.tenant, appointment_id)
    ctx.authorize("outcome.read", svc.appointment_resource(ctx.session, appt), PM.OPERATIONS)
    return view(ctx.session, ctx.tenant, appointment_id)


@router.post("/appointments/{appointment_id}/outcome")
def record_outcome(appointment_id: str, body: OutcomeIn, ctx: CtxDep) -> dict:
    """Record one reconciled outcome. Unknown stays open until this. A score cannot call this."""
    from homereach.persistence.outcome import record

    appt = svc.get_appointment(ctx.session, ctx.tenant, appointment_id)
    ctx.authorize("outcome.record", svc.appointment_resource(ctx.session, appt), PM.OPERATIONS)
    ctx.rate_limit("commands", ctx.app_state.settings.command_rate_per_minute)
    evidence = {
        key: value for key, value in {
            "encounter_reference": body.encounter_reference, "authenticated_evidence": body.authenticated_evidence,
            "source_ref": body.source_ref, "cause": body.cause,
        }.items() if value
    }
    row = record(
        ctx.session, ctx.tenant, appointment_id, body.command, R.RECONCILIATION_OWNER, ctx.actor, ctx.now,
        body.rationale, evidence, ctx.correlation_id, body.expected_version,
    )
    return {"appointment_id": row.appointment_id, "state": row.state, "version": row.version}


@router.get("/evaluation")
def evaluation(ctx: CtxDep) -> dict:
    ctx.authorize("evaluation.read", None, PM.QUALITY)
    import pathlib
    p = pathlib.Path(ctx.app_state.settings.evaluation_report)
    if not p.exists():
        raise DomainError(ProblemCode.NOT_FOUND, "evaluation report has not been generated")
    return json.loads(p.read_text(encoding="utf-8"))


def _audit_view(row: M.AuditEventRow) -> dict:
    """The chain facts a reviewer can read. Details, hashes and key ids stay off this response."""
    return {"seq": row.seq, "ts": row.ts, "kind": row.kind, "actor": row.actor, "action": row.action,
            "object": row.object, "purpose": row.purpose, "result": row.result}


@router.get("/audit")
def list_audit(ctx: CtxDep, cursor: int | None = None, limit: int = Query(50, ge=1, le=100)) -> dict:
    """This organization's audit chain, oldest first. Details are not included. Reading does not change the chain."""
    ctx.authorize("audit.read", None, PM.AUDIT)
    q = select(M.AuditEventRow).where(M.AuditEventRow.tenant == ctx.tenant).order_by(M.AuditEventRow.seq)
    if cursor is not None:
        q = q.where(M.AuditEventRow.seq > cursor)
    rows = list(ctx.session.execute(q.limit(limit + 1)).scalars())
    page = rows[:limit]
    return {"items": [_audit_view(r) for r in page], "next_cursor": str(page[-1].seq) if len(rows) > limit else None}


@router.get("/meta/problem-codes")
def problem_codes() -> dict:
    from homereach.domain.errors import HTTP_STATUS
    return {"codes": {c.value: s for c, s in HTTP_STATUS.items()}}


def utc_now() -> datetime:
    return datetime.now(UTC)
