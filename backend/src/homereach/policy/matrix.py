"""Executable authorization matrix (doc section 8, gap #32). Allow/deny by default; every request and worker command.

Dimensions: tenant, purpose, role, assignment/care-team relationship, object sensitivity, delegation, emergency access and
revocation. The same function is called by the API and by workers. CI proves denial of same-tenant wrong-role, wrong-purpose,
wrong-assignment actions, revoked sessions and altered job claims, with no side effects (callers run authorize() before any write).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homereach.domain import roles as R
from homereach.domain.errors import DomainError, ProblemCode
from homereach.security.keyring import KeyRing, as_ring

SENSITIVITY_ORDER = {"standard": 0, "restricted": 1, "specially_protected": 2}
MAX_EMERGENCY = timedelta(hours=4)

# purposes
TREATMENT = "treatment_coordination"
OPERATIONS = "operations"
QUALITY = "quality_review"
RESEARCH = "approved_research"
AUDIT = "audit"
PRIVACY = "privacy_rights"
ADMIN = "administration"
MODEL_GOV = "model_governance"


@dataclass(frozen=True)
class Rule:
    action: str
    roles: frozenset[str]
    purposes: frozenset[str]
    data_class: str
    require_assignment: bool = False
    max_sensitivity: str = "restricted"
    machine_only: bool = False
    emergency_ok: bool = False
    description: str = ""


def _r(action: str, roles: set[str], purposes: set[str], data_class: str, **kw: Any) -> Rule:
    return Rule(action, frozenset(roles), frozenset(purposes), data_class, **kw)


_STAFF = {R.COORDINATOR, R.SCHEDULER}
_TC = {TREATMENT, OPERATIONS}
_ACCESS_ADMINS = {R.TENANT_ADMIN, R.PRIVACY_OFFICER}

RULES: dict[str, Rule] = {
    r.action: r
    for r in [
        _r("workspace.read", _STAFF | {R.CLINICAL_REVIEWER, R.OPERATIONS_LEADER}, _TC, "operational"),
        _r("referral.list", _STAFF | {R.CLINICAL_REVIEWER}, _TC, "operational"),
        _r("referral.read", _STAFF | {R.CLINICAL_REVIEWER, R.FIELD_CLINICIAN}, _TC, "phi", emergency_ok=True),
        _r("referral.verify", {R.COORDINATOR}, {TREATMENT}, "phi", require_assignment=True),
        _r("referral.hold", _STAFF | {R.CLINICAL_REVIEWER}, _TC, "phi"),
        _r("referral.resume", _STAFF | {R.CLINICAL_REVIEWER}, _TC, "phi",
           description="lifts a scheduling hold; the referral returns to validation pending, not to ready"),
        _r("referral.flag_review", _STAFF | {R.CLINICAL_REVIEWER}, _TC, "phi",
           description="asks for clinical review from validation pending or ready; a score cannot create the flag"),
        _r("referral.clinical_clear", {R.CLINICAL_REVIEWER}, {TREATMENT}, "phi", require_assignment=True),
        _r("slots.read", _STAFF, _TC, "phi"),
        _r("proposal.create", _STAFF, _TC, "phi"),
        _r("appointment.book", _STAFF, {TREATMENT}, "phi"),
        _r("appointment.cancel", _STAFF, _TC, "phi"),
        _r("appointment.reschedule", _STAFF, _TC, "phi",
           description="replaces a confirmed visit with a pending reservation; not completed care and not a referral closure"),
        _r("appointment.check_in", {R.FIELD_CLINICIAN}, {TREATMENT}, "phi", require_assignment=True),
        _r("appointment.check_out", {R.FIELD_CLINICIAN}, {TREATMENT}, "phi", require_assignment=True),
        _r("appointment.complete", {R.FIELD_CLINICIAN, R.CLINICAL_REVIEWER}, {TREATMENT}, "phi", require_assignment=True),
        _r("appointment.no_show", {R.FIELD_CLINICIAN, R.SCHEDULER}, {TREATMENT}, "phi", require_assignment=True,
           description="patient was not present; not completed care and not a referral closure"),
        _r("appointment.service_incomplete", {R.FIELD_CLINICIAN, R.CLINICAL_REVIEWER}, {TREATMENT}, "phi", require_assignment=True,
           description="the visit happened and the service was not completed; not a no-show and not completed care"),
        _r("offline.sync", {R.FIELD_CLINICIAN}, {TREATMENT}, "phi", require_assignment=True),
        _r("referral.close", _STAFF, _TC, "phi", description="documented closure only; scores never close referrals"),
        _r("referral.record_completion", {R.FIELD_CLINICIAN, R.CLINICAL_REVIEWER}, {TREATMENT}, "phi", require_assignment=True,
           description="records completed care on a scheduled referral; not a closure for a decline or a withdrawn order"),
        _r("identity.list", {R.COORDINATOR}, _TC, "phi"),
        _r("identity.review", {R.COORDINATOR}, _TC, "phi", description="link vs distinct is always a human decision"),
        _r("reconciliation.report", {R.RECONCILIATION_OWNER, R.OPERATIONS_LEADER}, {OPERATIONS}, "operational"),
        _r("reconciliation.resolve", {R.RECONCILIATION_OWNER}, {OPERATIONS}, "phi"),
        _r("safety.read", {R.ON_CALL_SUPERVISOR, R.OPERATIONS_LEADER}, {OPERATIONS}, "phi",
           description="lone-worker alerts: appointment and clinician ids, planned end and the location reference given at check-in"),
        _r("safety.acknowledge", {R.ON_CALL_SUPERVISOR, R.OPERATIONS_LEADER}, {OPERATIONS}, "phi", emergency_ok=True,
           description="the backup responder is the operations leader"),
        _r("safety.close", {R.ON_CALL_SUPERVISOR, R.OPERATIONS_LEADER}, {OPERATIONS}, "phi",
           description="records the outcome of a missed check-in; the outcome cannot be changed"),
        _r("score.view", set(R.SCORE_VIEW_ROLES), {TREATMENT}, "phi", require_assignment=True,
           description="referral detail only; never list/queue; never schedulers"),
        _r("prediction.internal", {R.SYSTEM}, {TREATMENT}, "phi", machine_only=True),
        _r("evaluation.read", {R.APPLIED_SCIENTIST, R.CLINICAL_REVIEWER, R.OPERATIONS_LEADER, R.MODEL_APPROVER}, {QUALITY, RESEARCH, MODEL_GOV}, "aggregate"),
        _r("model.register", {R.APPLIED_SCIENTIST}, {MODEL_GOV}, "model"),
        _r("model.approve", {R.MODEL_APPROVER}, {MODEL_GOV}, "model"),
        _r("monitoring.read", {R.APPLIED_SCIENTIST, R.MODEL_APPROVER, R.OPERATIONS_LEADER}, {QUALITY, MODEL_GOV}, "aggregate"),
        _r("intervention.log", _STAFF, {TREATMENT, OPERATIONS}, "phi",
           description="assign/log study interventions; holdout units receive usual care only"),
        _r("experiment.manage", {R.APPLIED_SCIENTIST, R.OPERATIONS_LEADER}, {RESEARCH, QUALITY}, "aggregate"),
        _r("audit.read", {R.AUDITOR, R.PRIVACY_OFFICER}, {AUDIT, PRIVACY}, "audit"),
        _r("disclosures.read", {R.PRIVACY_OFFICER}, {PRIVACY}, "audit"),
        _r("export.downtime_schedule", {R.OPERATIONS_LEADER, R.SCHEDULER, R.ON_CALL_SUPERVISOR}, {OPERATIONS}, "phi"),
        _r("admin.reset_workspace", {R.PLATFORM_ADMIN}, {ADMIN}, "none"),
        _r("admin.recovery_epoch_read", {R.PLATFORM_ADMIN}, {ADMIN}, "none"),
        _r("admin.recovery_epoch_advance", {R.PLATFORM_ADMIN}, {ADMIN}, "none",
           description="restore fencing: invalidates every job claim issued before this moment"),
        _r("legalhold.read", {R.PRIVACY_OFFICER}, {PRIVACY}, "audit"),
        _r("legalhold.place", {R.PRIVACY_OFFICER}, {PRIVACY}, "audit", description="blocks retention purge for its scope"),
        _r("legalhold.release", {R.PRIVACY_OFFICER}, {PRIVACY}, "audit", description="needs a release reference; holds are never deleted"),
        _r("access.break_glass", set(R.BREAK_GLASS_ROLES), {TREATMENT, OPERATIONS}, "audit",
           description="time-boxed emergency access; a reason is mandatory and every use is reviewed afterwards by someone else"),
        _r("access.break_glass.end", set(R.BREAK_GLASS_ROLES) | _ACCESS_ADMINS, {TREATMENT, OPERATIONS, ADMIN, PRIVACY}, "audit",
           description="the holder ends their own grant; an access administrator can end anyone's"),
        _r("access.break_glass.review", _ACCESS_ADMINS, {ADMIN, PRIVACY}, "audit",
           description="never the person who used the access"),
        _r("access.review.read", _ACCESS_ADMINS | {R.AUDITOR}, {ADMIN, PRIVACY, AUDIT}, "audit",
           description="who holds which roles, who was last seen when, and every break-glass grant with its uses"),
        _r("access.subject.suspend", _ACCESS_ADMINS, {ADMIN, PRIVACY}, "audit",
           description="denies one subject in this tenant at once, without waiting for the identity provider; never oneself"),
        _r("access.subject.restore", _ACCESS_ADMINS, {ADMIN, PRIVACY}, "audit",
           description="asks to let a suspended subject back in; they stay suspended until someone else approves"),
        _r("access.subject.restore.approve", _ACCESS_ADMINS, {ADMIN, PRIVACY}, "audit",
           description="never the administrator who asked; only this step lets the subject back in"),
        _r("access.subject.restore.cancel", _ACCESS_ADMINS, {ADMIN, PRIVACY}, "audit",
           description="withdraws or declines a waiting restoration"),
        _r("access.subject.suspend.confirm", _ACCESS_ADMINS, {ADMIN, PRIVACY}, "audit",
           description="a second person in the other access role confirms a suspension that already took effect; never the person who suspended"),
        _r("access.attest", _ACCESS_ADMINS, {ADMIN, PRIVACY}, "audit",
           description="first signature on the access review report; refused while a break-glass review or a suspension confirmation is overdue; "
                       "it counts only once countersigned"),
        _r("access.attest.countersign", _ACCESS_ADMINS, {ADMIN, PRIVACY}, "audit",
           description="second signature, by someone in the other access role who is not the first signer; only this makes the sign-off count"),
        _r("access.attest.withdraw", _ACCESS_ADMINS, {ADMIN, PRIVACY}, "audit",
           description="withdraws a sign-off that is still waiting for its countersignature"),
        _r("job.purge", {R.SYSTEM}, {OPERATIONS}, "phi", machine_only=True,
           description="retention purge; dry run by default, never overrides a legal hold"),
        _r("job.ingest_source_event", {R.SYSTEM}, {OPERATIONS}, "phi", machine_only=True),
        _r("job.reconcile", {R.SYSTEM}, {OPERATIONS}, "phi", machine_only=True),
        _r("job.writeback_schedule", {R.SYSTEM}, {OPERATIONS}, "phi", machine_only=True),
        _r("job.send_notice", {R.SYSTEM}, {OPERATIONS}, "phi", machine_only=True,
           description="delivers a confirmation, reschedule or cancellation notice; delivery is not acknowledgement"),
        _r("job.publish_analytical", {R.SYSTEM}, {OPERATIONS}, "phi", machine_only=True,
           description="copies the change feed into the analytical store; does not score and does not change a referral"),
        _r("job.raise_safety", {R.SYSTEM}, {OPERATIONS}, "operational", machine_only=True,
           description="records a lone-worker alert for a visit still checked in past its planned end; does not page anyone"),
        _r("outcome.read", {R.RECONCILIATION_OWNER, R.OPERATIONS_LEADER}, {OPERATIONS}, "operational",
           description="reads the reconciled outcome; no row is open, which is not a negative label"),
        _r("outcome.record", {R.RECONCILIATION_OWNER}, {OPERATIONS}, "phi",
           description="records one reconciled outcome; a score cannot write it; unknown stays open until this record"),
    ]
}


@dataclass(frozen=True)
class EmergencyAccess:
    reason: str
    granted_at: datetime
    expires_at: datetime
    grant_id: str = ""  # the stored grant (ID-4), so every use can be tied back to it


@dataclass(frozen=True)
class Principal:
    subject: str
    tenant_id: str
    roles: frozenset[str]
    kind: str = "human"  # human | machine
    session_revoked: bool = False
    delegated_from: str | None = None
    emergency: EmergencyAccess | None = None
    job_commands: frozenset[str] = frozenset()  # machine identities: commands their job claim allows
    idp_sid: str | None = None  # the provider's session id (sid), when the access token carries one
    idp_jti: str | None = None  # this access token's id, when it is a short opaque string


@dataclass(frozen=True)
class Resource:
    tenant_id: str
    kind: str
    id: str
    assigned_to: frozenset[str] = frozenset()
    sensitivity: str = "standard"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    audit: dict[str, Any] = field(default_factory=dict)


def _deny(code: ProblemCode, reason: str, audit: dict[str, Any]) -> DomainError:
    audit["result"] = f"deny:{reason}"
    return DomainError(code, f"access denied: {reason}", {"audit": audit})


def authorize(
    principal: Principal,
    action: str,
    resource: Resource | None,
    purpose: str,
    now: datetime,
    correlation_id: str = "",
) -> Decision:
    """Raise DomainError on any denial. Callers MUST invoke this before any state change (no side effects on deny)."""
    audit: dict[str, Any] = {
        "actor": principal.subject,
        "tenant": principal.tenant_id,
        "action": action,
        "purpose": purpose,
        "object": f"{resource.kind}:{resource.id}" if resource else None,
        "correlation_id": correlation_id,
        "result": "allow",
    }
    rule = RULES.get(action)
    if rule is None:
        raise _deny(ProblemCode.AUTHORIZATION_DENIED, "unknown action (deny by default)", audit)
    if principal.session_revoked:
        raise _deny(ProblemCode.AUTHENTICATION_REQUIRED, "session revoked", audit)
    if resource is not None and resource.tenant_id != principal.tenant_id:
        raise _deny(ProblemCode.TENANT_MISMATCH, "cross-tenant access", audit)
    if rule.machine_only and principal.kind != "machine":
        raise _deny(ProblemCode.AUTHORIZATION_DENIED, "machine-only action", audit)
    if principal.kind == "machine" and not rule.machine_only:
        raise _deny(ProblemCode.AUTHORIZATION_DENIED, "machine identity may not run human actions", audit)
    if principal.kind == "machine" and action not in principal.job_commands:
        raise _deny(ProblemCode.AUTHORIZATION_DENIED, "job claim does not include command", audit)

    em = principal.emergency
    emergency_used = False
    if not (principal.roles & rule.roles):
        if em and rule.emergency_ok and _emergency_valid(em, now):
            emergency_used = True
        else:
            raise _deny(ProblemCode.AUTHORIZATION_DENIED, "role not permitted", audit)
    if purpose not in rule.purposes and not emergency_used:
        raise _deny(ProblemCode.AUTHORIZATION_DENIED, "purpose not permitted", audit)
    if resource is not None:
        if SENSITIVITY_ORDER.get(resource.sensitivity, 99) > SENSITIVITY_ORDER[rule.max_sensitivity] and not emergency_used:
            raise _deny(ProblemCode.AUTHORIZATION_DENIED, "object sensitivity exceeds rule", audit)
        if rule.require_assignment and not emergency_used:
            holders = {principal.subject} | ({principal.delegated_from} if principal.delegated_from else set())
            if not (holders & resource.assigned_to):
                raise _deny(ProblemCode.AUTHORIZATION_DENIED, "no assignment/care-team relationship", audit)
    if emergency_used:
        audit["result"] = "allow:emergency"
        audit["emergency_reason"] = em.reason if em else ""
        audit["emergency_grant_id"] = em.grant_id if em else ""
        audit["post_use_review_required"] = True
    return Decision(True, audit)


def _emergency_valid(em: EmergencyAccess, now: datetime) -> bool:
    return bool(em.reason.strip()) and em.granted_at <= now < em.expires_at and em.expires_at - em.granted_at <= MAX_EMERGENCY


def grant_emergency(reason: str, now: datetime, duration: timedelta = timedelta(hours=1)) -> EmergencyAccess:
    if not reason.strip():
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "emergency access requires a reason")
    if duration > MAX_EMERGENCY:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "emergency access expiry too long")
    return EmergencyAccess(reason, now, now + duration)


# ---- signed job claims (altered claim -> denial) ------------------------------------------------
@dataclass(frozen=True)
class JobClaim:
    job_id: str
    tenant_id: str
    command: str
    expires_at: datetime
    signature: str = ""
    epoch: int = 0  # recovery epoch the claim was issued under; part of the signed payload
    kid: str = ""  # id of the key that signed it (ID-2); part of the signed payload, empty for the single unnamed development key

    def payload(self) -> bytes:
        body = {"job": self.job_id, "tenant": self.tenant_id, "command": self.command, "exp": self.expires_at.isoformat(),
                "epoch": self.epoch}
        if self.kid:  # absent when empty, so claims signed before key ids existed still verify
            body["kid"] = self.kid
        return json.dumps(body, sort_keys=True).encode()


def sign_claim(claim: JobClaim, key: bytes | KeyRing) -> JobClaim:
    """Sign with the ring's active key (or the single key given). The key id travels inside the signed payload."""
    ring = as_ring(key, "job")
    unsigned = JobClaim(claim.job_id, claim.tenant_id, claim.command, claim.expires_at, "", claim.epoch, ring.active_id)
    _, sig = ring.sign(unsigned.payload())
    return JobClaim(unsigned.job_id, unsigned.tenant_id, unsigned.command, unsigned.expires_at, sig, unsigned.epoch, unsigned.kid)


def principal_from_claim(claim: JobClaim, key: bytes | KeyRing, now: datetime, min_epoch: int = 0) -> Principal:
    """`min_epoch` is the current recovery epoch. Restores advance it, so a claim issued before the restore is refused even
    if it is validly signed and unexpired (recovery fencing, Appendix A #41). The epoch is signed, so it cannot be raised by hand.
    A claim signed by a key that has been removed from the ring is refused like any other bad signature."""
    if not as_ring(key, "job").verify(claim.kid, claim.payload(), claim.signature):
        raise DomainError(ProblemCode.AUTHORIZATION_DENIED, "job claim signature invalid")
    if claim.epoch < min_epoch:
        raise DomainError(ProblemCode.AUTHORIZATION_DENIED, "job claim predates the current recovery epoch")
    if claim.expires_at <= now:
        raise DomainError(ProblemCode.AUTHENTICATION_REQUIRED, "job claim expired")
    return Principal(
        subject=f"job:{claim.job_id}",
        tenant_id=claim.tenant_id,
        roles=frozenset({R.SYSTEM}),
        kind="machine",
        job_commands=frozenset({claim.command}),
    )


def export_matrix() -> dict[str, Any]:
    """Versioned, reviewable matrix document (docs/policy-matrix.json)."""
    return {
        "version": "1",
        "default": "deny",
        "rules": [
            {
                "action": r.action,
                "roles": sorted(r.roles),
                "purposes": sorted(r.purposes),
                "data_class": r.data_class,
                "require_assignment": r.require_assignment,
                "max_sensitivity": r.max_sensitivity,
                "machine_only": r.machine_only,
                "emergency_ok": r.emergency_ok,
                "notes": r.description,
            }
            for r in sorted(RULES.values(), key=lambda r: r.action)
        ],
    }
