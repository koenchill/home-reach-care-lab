"""Access governance API (ID-4): break-glass, suspend/restore, the access review report and its sign-off.

Design and limits: docs/governance/access-governance.md. Routes authorize through the matrix before any write, like the rest of
the API. Free text (reasons, notes) is stored on the record and shown to reviewers; it is never written to the audit chain.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from homereach.persistence import access
from homereach.policy import matrix as PM

from .context import Ctx, open_ctx

router = APIRouter(prefix="/api/v1/access", tags=["access governance"])
CtxDep = Annotated[Ctx, Depends(open_ctx)]
SubjectPath = Annotated[str, Path(pattern=r"^[A-Za-z0-9._:@-]{1,64}$")]
GrantPath = Annotated[str, Path(pattern=r"^bg-[0-9a-f]{12}$")]
AttestationPath = Annotated[str, Path(pattern=r"^att-[0-9a-f]{12}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BreakGlassIn(Strict):
    reason: str = Field(min_length=10, max_length=300, description="Why normal access is not enough right now. No patient identifiers.")
    minutes: int = Field(default=access.DEFAULT_MINUTES, ge=access.MIN_MINUTES, le=int(PM.MAX_EMERGENCY.total_seconds() // 60))


class ReviewIn(Strict):
    outcome: Literal["appropriate", "inappropriate"]
    comment: str = Field(default="", max_length=300)


class SuspendIn(Strict):
    reason: str = Field(min_length=3, max_length=300)


class AttestIn(Strict):
    report_digest: str = Field(pattern=r"^[0-9a-f]{64}$", description="The `digest` of the report that was read.")
    comment: str = Field(default="", max_length=300)


class DistinctPerson(Strict):
    confirm_distinct_person: Literal[True] = Field(
        description="Must be true: you state that you are a different person from the one who started this, not a second account of theirs. "
                    "The service cannot tell, so the statement is recorded.")


class CountersignIn(DistinctPerson):
    report_digest: str = Field(pattern=r"^[0-9a-f]{64}$", description="The `digest` of the report you read (not the first signer's).")
    comment: str = Field(default="", max_length=300)


@router.post("/break-glass", status_code=201)
def take_break_glass(body: BreakGlassIn, ctx: CtxDep) -> dict:
    """Take time-boxed emergency access for the actions the policy matrix marks as emergency-eligible. One at a time, at most three
    a day, never more than four hours. Every use is audited, and someone else must review the grant afterwards."""
    ctx.authorize("access.break_glass", None, PM.TREATMENT, details={"minutes": body.minutes})
    ctx.rate_limit("access", ctx.app_state.settings.command_rate_per_minute)
    g = access.request_break_glass(ctx.session, ctx.app_state.audit_sink, ctx.principal, body.reason, body.minutes, ctx.now,
                                   ctx.correlation_id)
    ctx.app_state.metrics.break_glass_grants.inc()
    return access.grant_view(g, ctx.now)


@router.post("/break-glass/{grant_id}/end")
def end_break_glass(grant_id: GrantPath, ctx: CtxDep) -> dict:
    """End emergency access early. The holder can end their own; a tenant administrator or privacy officer can end anyone's."""
    ctx.authorize("access.break_glass.end", None, PM.ADMIN, details={"grant_id": grant_id})
    g = access.get_grant(ctx.session, ctx.tenant, grant_id)
    access.end_break_glass(ctx.session, ctx.app_state.audit_sink, ctx.principal, g, ctx.now, ctx.correlation_id)
    return access.grant_view(g, ctx.now)


@router.post("/break-glass/{grant_id}/review")
def review_break_glass(grant_id: GrantPath, body: ReviewIn, ctx: CtxDep) -> dict:
    """Record whether an emergency access was appropriate. Not by the person who used it, and only once it is over."""
    ctx.authorize("access.break_glass.review", None, PM.PRIVACY, details={"grant_id": grant_id})
    g = access.get_grant(ctx.session, ctx.tenant, grant_id)
    access.review_break_glass(ctx.session, ctx.app_state.audit_sink, ctx.principal, g, body.outcome, body.comment, ctx.now,
                              ctx.correlation_id)
    return access.grant_view(g, ctx.now)


@router.post("/subjects/{subject}/suspend")
def suspend_subject(subject: SubjectPath, body: SuspendIn, ctx: CtxDep) -> dict:
    """Deny one subject in this tenant at once, ending any emergency access they hold. The identity provider must also be updated."""
    ctx.authorize("access.subject.suspend", None, PM.ADMIN, details={"subject": subject})
    row = access.suspend(ctx.session, ctx.app_state.audit_sink, ctx.principal, subject, body.reason, ctx.now, ctx.correlation_id)
    return {"subject": row.subject, "suspended": True, "suspended_at": row.suspended_at.isoformat() if row.suspended_at else None,
            "confirmation": access.confirmation_state(row, ctx.now),
            "confirm_by": (row.suspended_at + access.SUSPEND_CONFIRM_WITHIN).isoformat() if row.suspended_at else None,
            "confirm_by_role": access.needs_role(row.suspended_by_roles),
            "note": "Also remove or disable this subject in the identity provider; suspending here only denies them in this service. "
                    "Someone in the other access role must confirm this suspension, or it is flagged."}


@router.post("/subjects/{subject}/suspend/confirm")
def confirm_suspension(subject: SubjectPath, body: DistinctPerson, ctx: CtxDep) -> dict:
    """Second person for a suspension that already took effect: someone in the other access role, not the person who suspended.
    Late is allowed and recorded as late. To disagree, use the restore steps (which take two administrators)."""
    ctx.authorize("access.subject.suspend.confirm", None, PM.ADMIN, details={"subject": subject})
    row = access.confirm_suspension(ctx.session, ctx.app_state.audit_sink, ctx.principal, subject, ctx.now, ctx.correlation_id)
    return {"subject": row.subject, "suspended": True, "confirmation": access.confirmation_state(row, ctx.now),
            "confirmed_by": row.suspend_confirmed_by}


@router.post("/subjects/{subject}/restore")
def request_restore_subject(subject: SubjectPath, ctx: CtxDep) -> dict:
    """First of two steps to let a suspended subject back in. They stay suspended until a different administrator approves."""
    ctx.authorize("access.subject.restore", None, PM.ADMIN, details={"subject": subject})
    row = access.request_restore(ctx.session, ctx.app_state.audit_sink, ctx.principal, subject, ctx.now, ctx.correlation_id)
    return {"subject": row.subject, "suspended": True, "restore_state": "pending_approval", "requested_by": row.restore_requested_by,
            "valid_until": (ctx.now + access.RESTORE_REQUEST_VALID).isoformat()}


@router.post("/subjects/{subject}/restore/approve")
def approve_restore_subject(subject: SubjectPath, ctx: CtxDep) -> dict:
    """Second step, by an administrator other than the one who asked. Only this lets the subject back in."""
    ctx.authorize("access.subject.restore.approve", None, PM.ADMIN, details={"subject": subject})
    row = access.approve_restore(ctx.session, ctx.app_state.audit_sink, ctx.principal, subject, ctx.now, ctx.correlation_id)
    return {"subject": row.subject, "suspended": False}


@router.post("/subjects/{subject}/restore/cancel")
def cancel_restore_subject(subject: SubjectPath, ctx: CtxDep) -> dict:
    """Withdraw or decline a waiting restoration. The subject stays suspended."""
    ctx.authorize("access.subject.restore.cancel", None, PM.ADMIN, details={"subject": subject})
    row = access.cancel_restore(ctx.session, ctx.app_state.audit_sink, ctx.principal, subject, ctx.now, ctx.correlation_id)
    return {"subject": row.subject, "suspended": True, "restore_state": "none"}


@router.get("/review-report")
def review_report(ctx: CtxDep, since_days: int = Query(access.REPORT_DAYS, ge=1, le=366)) -> dict:
    """The periodic access review: every subject seen (roles, first and last seen, dormant, suspended), every break-glass grant in
    the window with its uses read back from the audit chain, and when the last sign-off was."""
    ctx.authorize("access.review.read", None, PM.PRIVACY, details={"since_days": since_days})
    return access.build_report(ctx.session, ctx.tenant, ctx.now, since_days)


@router.get("/matrix")
def access_matrix(ctx: CtxDep) -> dict:
    """The authorization rules the service uses. Read only. The default is deny."""
    ctx.authorize("access.review.read", None, PM.PRIVACY)
    return PM.export_matrix()


@router.post("/attestations", status_code=201)
def attest_review(body: AttestIn, ctx: CtxDep) -> dict:
    """First signature on the report that was read (by its digest). It does not yet count: someone in the other access role who is
    not you must read the report and countersign within seven days. Refused if the report changed since you read it, while a
    break-glass review or a suspension confirmation is overdue, or while another sign-off is waiting."""
    ctx.authorize("access.attest", None, PM.PRIVACY, details={"report_digest": body.report_digest})
    a = access.attest(ctx.session, ctx.app_state.audit_sink, ctx.principal, body.report_digest, body.comment, ctx.now, ctx.correlation_id)
    return access.attestation_view(a, ctx.now)


@router.post("/attestations/{attestation_id}/countersign")
def countersign_attestation(attestation_id: AttestationPath, body: CountersignIn, ctx: CtxDep) -> dict:
    """Second signature, by someone in the other access role. You sign the digest of the report you read; the first signer's digest
    is kept beside it. Only this makes the sign-off count."""
    ctx.authorize("access.attest.countersign", None, PM.PRIVACY, details={"attestation_id": attestation_id})
    a = access.get_attestation(ctx.session, ctx.tenant, attestation_id)
    access.countersign(ctx.session, ctx.app_state.audit_sink, ctx.principal, a, body.report_digest, body.comment, ctx.now,
                       ctx.correlation_id)
    return access.attestation_view(a, ctx.now)


@router.post("/attestations/{attestation_id}/withdraw")
def withdraw_attestation(attestation_id: AttestationPath, ctx: CtxDep) -> dict:
    """Withdraw a sign-off that is waiting for its countersignature. Either access administrator can."""
    ctx.authorize("access.attest.withdraw", None, PM.PRIVACY, details={"attestation_id": attestation_id})
    a = access.get_attestation(ctx.session, ctx.tenant, attestation_id)
    access.withdraw_attestation(ctx.session, ctx.app_state.audit_sink, ctx.principal, a, ctx.now, ctx.correlation_id)
    return access.attestation_view(a, ctx.now)
