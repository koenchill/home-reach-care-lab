"""Access governance (ID-4): a register of who uses each tenant, a local suspend switch, time-boxed break-glass, and the periodic
access review.

What this does and does not own. The identity provider owns identities and roles; it grants and removes them. This module owns what
the application can honestly do about them: record what it observed (who, with which roles, since when, last seen when), deny a
subject at once without waiting for a token to expire, let a person take emergency access for a short, stated, reviewed period, and
produce the evidence a periodic review needs. It cannot remove a role from the identity provider; suspending a subject here asks for
that to be done there.

Every change goes to the audit chain. Free text (reasons, notes) is kept in the row, never in the chain, because the chain cannot be
corrected if something unsuitable gets in. The chain carries ids, actions and outcomes.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from homereach.domain import roles as R
from homereach.domain.errors import DomainError, ProblemCode
from homereach.policy import matrix as PM

from . import models as M
from .audit_sink import SqlAuditSink
from .services import new_id

OBSERVE_EVERY = timedelta(minutes=15)  # how often a subject's "last seen" is written; bounds the write load of the register
DORMANT_AFTER = timedelta(days=90)
ATTEST_EVERY = timedelta(days=90)
REVIEW_WITHIN = timedelta(hours=72)  # after a grant ends, someone else must have reviewed it by then
RESTORE_REQUEST_VALID = timedelta(days=7)  # a request to restore a suspended subject waits this long for a second administrator
DEFAULT_MINUTES, MIN_MINUTES = 60, 5
MAX_GRANTS_PER_DAY = 3
USES_SHOWN = 50
REPORT_DAYS = 90
ACCESS_ADMINS = frozenset({R.TENANT_ADMIN, R.PRIVACY_OFFICER})
# Dual control (ID-4). A suspension takes effect at once, because speed protects people; a person in the other access role confirms it
# within this time, or it is flagged. Proposals for the privacy officer and tenant administrators to confirm (H0.8).
SUSPEND_CONFIRM_WITHIN = timedelta(hours=72)
COUNTERSIGN_VALID = timedelta(days=7)  # a sign-off waits this long for the second person; an old one is not countersigned by habit


def _conflict(message: str) -> DomainError:
    return DomainError(ProblemCode.VERSION_CONFLICT, message)


def _denied(message: str) -> DomainError:
    return DomainError(ProblemCode.AUTHORIZATION_DENIED, message)


def other_role_holder(first_roles: Any, second_roles: Any) -> bool:
    """Does the second person hold an access-administrator role the first person did not? That is what "the other role" means: a
    tenant administrator's action is finished by a privacy officer and the other way round. Two cases have no other role to ask for,
    and then any different person qualifies (the caller has already checked it is a different person): the first person held both
    roles, or the record is from before the roles were kept."""
    first, second = set(first_roles or ()) & ACCESS_ADMINS, set(second_roles or ()) & ACCESS_ADMINS
    if not second:
        return False
    if not first or first >= ACCESS_ADMINS:
        return True
    return bool(second - first)


def needs_role(first_roles: Any) -> str:
    first = set(first_roles or ()) & ACCESS_ADMINS
    wanted = ACCESS_ADMINS - first if first and not first >= ACCESS_ADMINS else ACCESS_ADMINS
    return " or ".join(sorted(wanted))


# ---- per request: observe, suspend, break-glass ----------------------------------------------------------------------------------
def enrich(session: Session, sink: SqlAuditSink, principal: PM.Principal, now: datetime, correlation_id: str) -> PM.Principal:
    """Called for every authenticated human request, inside the tenant transaction. Registers the subject (first sighting and role
    changes are audited), applies a local suspension, and attaches any break-glass grant that is in force."""
    if principal.kind != "human":
        return principal
    row = _observe(session, sink, principal, now, correlation_id)
    if row.suspended:
        return replace(principal, session_revoked=True)
    grant = active_grant(session, principal.tenant_id, principal.subject, now)
    if grant is not None:
        return replace(principal, emergency=PM.EmergencyAccess(grant.reason, grant.granted_at, grant.expires_at, grant.id))
    return principal


def _observe(session: Session, sink: SqlAuditSink, principal: PM.Principal, now: datetime, correlation_id: str) -> M.AccessSubject:
    roles = sorted(principal.roles)
    row = session.get(M.AccessSubject, (principal.tenant_id, principal.subject))
    if row is None:
        row = M.AccessSubject(tenant_id=principal.tenant_id, subject=principal.subject, roles=roles, first_seen_at=now,
                              last_seen_at=now, suspended=False)
        session.add(row)
        session.flush()  # two first requests at once: one hits the primary key and gets a 409 to retry (the global handler)
        _audit(sink, session, principal.subject, principal.tenant_id, "access.subject_first_seen", correlation_id,
               object_=f"subject:{principal.subject}", details={"roles": roles, "privileged": sorted(set(roles) & R.PRIVILEGED_ROLES)})
        return row
    changed = set(roles) != set(row.roles or [])
    if changed or row.first_seen_at is None:
        before = set(row.roles or [])
        row.roles = roles
        row.first_seen_at = row.first_seen_at or now
        _audit(sink, session, principal.subject, principal.tenant_id, "access.roles_changed", correlation_id,
               object_=f"subject:{principal.subject}",
               details={"added": sorted(set(roles) - before), "removed": sorted(before - set(roles)),
                        "privileged_added": sorted((set(roles) - before) & R.PRIVILEGED_ROLES)})
    if row.last_seen_at is None or now - row.last_seen_at >= OBSERVE_EVERY or changed:
        row.last_seen_at = now
    return row


def active_grant(session: Session, tenant: str, subject: str, now: datetime) -> M.AccessGrant | None:
    return session.execute(select(M.AccessGrant).where(
        M.AccessGrant.tenant_id == tenant, M.AccessGrant.subject == subject, M.AccessGrant.ended_at.is_(None),
        M.AccessGrant.granted_at <= now, M.AccessGrant.expires_at > now)
        .order_by(M.AccessGrant.granted_at.desc()).limit(1)).scalar_one_or_none()


def record_use(session: Session, grant_id: str, now: datetime) -> None:
    g = session.get(M.AccessGrant, grant_id)
    if g is not None:
        g.use_count = (g.use_count or 0) + 1
        g.last_used_at = now


def _audit(sink: SqlAuditSink, session: Session, actor: str, tenant: str, action: str, correlation_id: str, *, object_: str | None,
           details: dict[str, Any], kind: str = "auth", purpose: str = PM.ADMIN, result: str = "allow") -> int:
    return sink.append(session, kind=kind, actor=actor, tenant=tenant, action=action, purpose=purpose, result=result,
                       correlation_id=correlation_id, object=object_, details=details).seq


# ---- break-glass ----------------------------------------------------------------------------------------------------------------------
def grant_state(g: M.AccessGrant, now: datetime) -> str:
    return "ended" if g.ended_at is not None else "expired" if g.expires_at <= now else "active"


def request_break_glass(session: Session, sink: SqlAuditSink, principal: PM.Principal, reason: str, minutes: int, now: datetime,
                        correlation_id: str) -> M.AccessGrant:
    if not R.BREAK_GLASS_ROLES & principal.roles:
        raise _denied("your role may not take emergency access")
    if minutes < MIN_MINUTES:
        raise DomainError(ProblemCode.VALIDATION_ERROR, f"emergency access lasts at least {MIN_MINUTES} minutes")
    em = PM.grant_emergency(reason, now, timedelta(minutes=minutes))  # rejects an empty reason and anything over the maximum
    if (cur := active_grant(session, principal.tenant_id, principal.subject, now)) is not None:
        raise _conflict(f"you already have emergency access until {cur.expires_at.isoformat()}; end it first to start another")
    recent = session.execute(select(func.count()).select_from(M.AccessGrant).where(
        M.AccessGrant.tenant_id == principal.tenant_id, M.AccessGrant.subject == principal.subject,
        M.AccessGrant.granted_at > now - timedelta(days=1))).scalar_one()
    if recent >= MAX_GRANTS_PER_DAY:
        raise _denied(f"emergency access was taken {MAX_GRANTS_PER_DAY} times in the last day; ask a tenant administrator")
    g = M.AccessGrant(id=new_id("bg"), tenant_id=principal.tenant_id, subject=principal.subject, roles=sorted(principal.roles),
                      reason=em.reason.strip(), granted_at=em.granted_at, expires_at=em.expires_at, use_count=0,
                      review_due_at=em.expires_at + REVIEW_WITHIN)
    session.add(g)
    session.flush()
    g.granted_audit_seq = _audit(
        sink, session, principal.subject, principal.tenant_id, "access.break_glass.grant", correlation_id, object_=f"grant:{g.id}",
        kind="emergency_access", purpose=PM.TREATMENT,
        details={"grant_id": g.id, "minutes": minutes, "expires_at": g.expires_at.isoformat(),
                 "review_due_at": g.review_due_at.isoformat()})
    return g


def get_grant(session: Session, tenant: str, grant_id: str) -> M.AccessGrant:
    g = session.get(M.AccessGrant, grant_id)
    if g is None or g.tenant_id != tenant:
        raise DomainError(ProblemCode.NOT_FOUND, "emergency access grant not found")
    return g


def end_break_glass(session: Session, sink: SqlAuditSink, principal: PM.Principal, g: M.AccessGrant, now: datetime,
                    correlation_id: str) -> M.AccessGrant:
    if g.subject != principal.subject and not (principal.roles & ACCESS_ADMINS):
        raise DomainError(ProblemCode.NOT_FOUND, "emergency access grant not found")  # not yours: indistinguishable from absent
    if grant_state(g, now) != "active":
        raise _conflict("this emergency access is already over")
    g.ended_at, g.ended_by = now, principal.subject
    _audit(sink, session, principal.subject, principal.tenant_id, "access.break_glass.end", correlation_id, object_=f"grant:{g.id}",
           kind="emergency_access", purpose=PM.ADMIN, details={"grant_id": g.id, "uses": g.use_count or 0})
    return g


def review_break_glass(session: Session, sink: SqlAuditSink, principal: PM.Principal, g: M.AccessGrant, outcome: str, note: str,
                       now: datetime, correlation_id: str) -> M.AccessGrant:
    if outcome not in ("appropriate", "inappropriate"):
        raise DomainError(ProblemCode.VALIDATION_ERROR, "outcome must be 'appropriate' or 'inappropriate'")
    if outcome == "inappropriate" and not note.strip():
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "an 'inappropriate' finding needs a comment saying why")
    if g.subject == principal.subject:
        raise _denied("emergency access cannot be reviewed by the person who used it")
    if grant_state(g, now) == "active":
        raise _conflict("review starts once the emergency access is over")
    if g.reviewed_at is not None:
        raise _conflict("this emergency access was already reviewed")
    g.reviewed_by, g.reviewed_at, g.review_outcome, g.review_note = principal.subject, now, outcome, note.strip() or None
    g.reviewed_audit_seq = _audit(
        sink, session, principal.subject, principal.tenant_id, "access.break_glass.review", correlation_id, object_=f"grant:{g.id}",
        kind="emergency_access", purpose=PM.PRIVACY, details={"grant_id": g.id, "outcome": outcome, "uses": g.use_count or 0})
    return g


def review_status(g: M.AccessGrant, now: datetime) -> str:
    if g.reviewed_at is not None:
        return "reviewed"
    if grant_state(g, now) == "active":
        return "open"
    return "overdue" if now > g.review_due_at else "pending"


def overdue_reviews(session: Session, tenant: str, now: datetime) -> int:
    return session.execute(select(func.count()).select_from(M.AccessGrant).where(
        M.AccessGrant.tenant_id == tenant, M.AccessGrant.reviewed_at.is_(None), M.AccessGrant.review_due_at < now)).scalar_one()


# ---- suspend and restore ------------------------------------------------------------------------------------------------------------
def suspend(session: Session, sink: SqlAuditSink, principal: PM.Principal, subject: str, reason: str, now: datetime,
            correlation_id: str) -> M.AccessSubject:
    if subject == principal.subject:
        raise _denied("you cannot suspend yourself")
    row = session.get(M.AccessSubject, (principal.tenant_id, subject))
    if row is None:  # offboarding someone who has never been seen here is allowed
        row = M.AccessSubject(tenant_id=principal.tenant_id, subject=subject, roles=[], suspended=False)
        session.add(row)
    if row.suspended:
        raise _conflict("this subject is already suspended")
    row.suspended, row.suspended_at, row.suspended_by, row.suspend_reason = True, now, principal.subject, reason.strip()
    row.suspended_by_roles = sorted(principal.roles & ACCESS_ADMINS)  # decides who may confirm: the other role
    row.suspend_confirmed_by = row.suspend_confirmed_at = None  # a fresh suspension needs its own confirmation
    ended = 0
    for g in session.execute(select(M.AccessGrant).where(
            M.AccessGrant.tenant_id == principal.tenant_id, M.AccessGrant.subject == subject, M.AccessGrant.ended_at.is_(None),
            M.AccessGrant.expires_at > now)).scalars():
        g.ended_at, g.ended_by = now, principal.subject
        ended += 1
    session.flush()
    _audit(sink, session, principal.subject, principal.tenant_id, "access.subject.suspend", correlation_id, object_=f"subject:{subject}",
           purpose=PM.ADMIN, details={"ended_grants": ended, "confirm_by": (now + SUSPEND_CONFIRM_WITHIN).isoformat(),
                                      "suspended_by_roles": row.suspended_by_roles})
    return row


def confirmation_state(row: M.AccessSubject, now: datetime) -> str | None:
    """None for someone who is not suspended; otherwise confirmed, pending (inside the time allowed) or overdue."""
    if not row.suspended:
        return None
    if row.suspend_confirmed_at is not None:
        return "confirmed"
    if row.suspended_at is None or now > row.suspended_at + SUSPEND_CONFIRM_WITHIN:
        return "overdue"
    return "pending"


def overdue_confirmations(session: Session, tenant: str, now: datetime) -> int:
    """Suspensions that nobody in the other role has confirmed, past the time allowed."""
    return session.execute(select(func.count()).select_from(M.AccessSubject).where(
        M.AccessSubject.tenant_id == tenant, M.AccessSubject.suspended.is_(True), M.AccessSubject.suspend_confirmed_at.is_(None),
        M.AccessSubject.suspended_at < now - SUSPEND_CONFIRM_WITHIN)).scalar_one()


def confirm_suspension(session: Session, sink: SqlAuditSink, principal: PM.Principal, subject: str, now: datetime,
                       correlation_id: str) -> M.AccessSubject:
    """Second person for a suspension: someone in the other access role, not the person who suspended. The suspension already holds;
    this records that a second person agrees. Late is allowed, and recorded as late. The route requires the caller to state that they
    are a different person, because the service cannot tell whether two accounts belong to one human."""
    row = _suspended(session, principal, subject)
    if row.suspend_confirmed_at is not None:
        raise _conflict("this suspension was already confirmed")
    if subject == principal.subject:
        raise _denied("you cannot confirm your own suspension")
    if row.suspended_by == principal.subject:
        raise _denied("a different person must confirm this suspension")
    if not other_role_holder(row.suspended_by_roles, principal.roles):
        raise _denied(f"this suspension must be confirmed by someone holding the {needs_role(row.suspended_by_roles)} role")
    late = confirmation_state(row, now) == "overdue"
    row.suspend_confirmed_by, row.suspend_confirmed_at = principal.subject, now
    session.flush()
    _audit(sink, session, principal.subject, principal.tenant_id, "access.subject.suspend.confirm", correlation_id,
           object_=f"subject:{subject}", purpose=PM.ADMIN,
           details={"suspended_by": row.suspended_by, "late": late, "distinct_person_attested": True})
    return row


def _suspended(session: Session, principal: PM.Principal, subject: str) -> M.AccessSubject:
    row = session.get(M.AccessSubject, (principal.tenant_id, subject))
    if row is None or not row.suspended:
        raise _conflict("this subject is not suspended")
    return row


def pending_restore(row: M.AccessSubject, now: datetime) -> bool:
    """A request waits for a second administrator, and only for `RESTORE_REQUEST_VALID`: an old request is not approved by habit."""
    return bool(row.suspended and row.restore_requested_by and row.restore_requested_at
                and now - row.restore_requested_at <= RESTORE_REQUEST_VALID)


def request_restore(session: Session, sink: SqlAuditSink, principal: PM.Principal, subject: str, now: datetime,
                    correlation_id: str) -> M.AccessSubject:
    """First of two steps. The subject stays suspended. A different access administrator must approve."""
    row = _suspended(session, principal, subject)
    if pending_restore(row, now):
        raise _conflict("a restoration for this subject is already waiting for a second administrator")
    row.restore_requested_by, row.restore_requested_at = principal.subject, now
    session.flush()
    _audit(sink, session, principal.subject, principal.tenant_id, "access.subject.restore.request", correlation_id,
           object_=f"subject:{subject}", purpose=PM.ADMIN, details={})
    return row


def approve_restore(session: Session, sink: SqlAuditSink, principal: PM.Principal, subject: str, now: datetime,
                    correlation_id: str) -> M.AccessSubject:
    """Second step, by someone other than the person who asked. Only now is the subject let back in."""
    row = _suspended(session, principal, subject)
    if not pending_restore(row, now):
        raise _conflict("nobody has asked to restore this subject, or the request has expired: ask again")
    if row.restore_requested_by == principal.subject:
        raise _denied("a different administrator must approve this restoration")
    if subject == principal.subject:
        raise _denied("you cannot approve your own restoration")
    requested_by = row.restore_requested_by
    row.suspended, row.restore_requested_by, row.restore_requested_at = False, None, None
    session.flush()
    _audit(sink, session, principal.subject, principal.tenant_id, "access.subject.restore", correlation_id, object_=f"subject:{subject}",
           purpose=PM.ADMIN, details={"requested_by": requested_by})
    return row


def cancel_restore(session: Session, sink: SqlAuditSink, principal: PM.Principal, subject: str, now: datetime,
                   correlation_id: str) -> M.AccessSubject:
    """Withdraw or decline a restoration that is waiting. Either administrator can; the subject stays suspended."""
    row = _suspended(session, principal, subject)
    if not pending_restore(row, now):
        raise _conflict("nobody has asked to restore this subject, or the request has expired")
    row.restore_requested_by, row.restore_requested_at = None, None
    session.flush()
    _audit(sink, session, principal.subject, principal.tenant_id, "access.subject.restore.cancel", correlation_id,
           object_=f"subject:{subject}", purpose=PM.ADMIN, details={})
    return row


# ---- the review report and its attestation --------------------------------------------------------------------------------------------
def _iso(ts: datetime | None) -> str | None:
    return ts.isoformat() if ts else None


def _uses(session: Session, tenant: str, grants: list[M.AccessGrant]) -> dict[str, list[dict[str, Any]]]:
    """Every use of each grant, read back from the audit chain (the grant row only counts them)."""
    out: dict[str, list[dict[str, Any]]] = {g.id: [] for g in grants}
    if not grants:
        return out
    rows = session.execute(select(M.AuditEventRow).where(
        M.AuditEventRow.tenant == tenant, M.AuditEventRow.kind == "emergency_access",
        M.AuditEventRow.actor.in_({g.subject for g in grants})).order_by(M.AuditEventRow.seq)).scalars()
    for r in rows:
        gid = (r.details or {}).get("grant_id")
        if gid in out and not r.action.startswith("access.break_glass."):
            out[gid].append({"audit_seq": r.seq, "at": r.ts, "action": r.action, "object": r.object})
    return out


def grant_view(g: M.AccessGrant, now: datetime, uses: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": g.id, "subject": g.subject, "roles": list(g.roles or []), "reason": g.reason, "state": grant_state(g, now),
        "granted_at": _iso(g.granted_at), "expires_at": _iso(g.expires_at), "ended_at": _iso(g.ended_at), "ended_by": g.ended_by,
        "use_count": g.use_count or 0, "last_used_at": _iso(g.last_used_at), "granted_audit_seq": g.granted_audit_seq,
        "review": {"status": review_status(g, now), "due_at": _iso(g.review_due_at), "outcome": g.review_outcome,
                   "by": g.reviewed_by, "at": _iso(g.reviewed_at), "comment": g.review_note, "audit_seq": g.reviewed_audit_seq},
    }
    if uses is not None:
        view["uses"] = uses[:USES_SHOWN]
        view["uses_truncated"] = len(uses) > USES_SHOWN
    return view


def build_report(session: Session, tenant: str, now: datetime, since_days: int = REPORT_DAYS) -> dict[str, Any]:
    """Everything a periodic access review reads, in one document. `digest` covers the content (not the time it was generated), so
    an attestation can name exactly what the attester saw."""
    subjects = session.execute(select(M.AccessSubject).where(M.AccessSubject.tenant_id == tenant)
                               .order_by(M.AccessSubject.subject)).scalars().all()
    principals = []
    for s in subjects:
        roles = sorted(s.roles or [])
        principals.append({
            "subject": s.subject, "roles": roles, "privileged": bool(set(roles) & R.PRIVILEGED_ROLES),
            "first_seen_at": _iso(s.first_seen_at), "last_seen_at": _iso(s.last_seen_at),
            "dormant": (not s.suspended) and (s.last_seen_at is None or now - s.last_seen_at > DORMANT_AFTER),
            "suspended": bool(s.suspended), "suspended_at": _iso(s.suspended_at), "suspended_by": s.suspended_by,
            "restore_requested_by": s.restore_requested_by if pending_restore(s, now) else None,
            "restore_requested_at": _iso(s.restore_requested_at) if pending_restore(s, now) else None,
            "suspension_confirmation": confirmation_state(s, now),
            "suspension_confirmed_by": s.suspend_confirmed_by if s.suspended else None,
            "suspension_confirmed_at": _iso(s.suspend_confirmed_at) if s.suspended else None,
            "suspension_confirm_by": _iso(s.suspended_at + SUSPEND_CONFIRM_WITHIN) if s.suspended and s.suspended_at else None,
        })
    cutoff = now - timedelta(days=since_days)
    grants = session.execute(select(M.AccessGrant).where(
        M.AccessGrant.tenant_id == tenant, (M.AccessGrant.granted_at >= cutoff) | M.AccessGrant.reviewed_at.is_(None))
        .order_by(M.AccessGrant.granted_at, M.AccessGrant.id)).scalars().all()
    uses = _uses(session, tenant, list(grants))
    grant_views = [grant_view(g, now, uses[g.id]) for g in grants]
    recent = session.execute(select(M.AccessAttestation).where(M.AccessAttestation.tenant_id == tenant)
                             .order_by(M.AccessAttestation.attested_at.desc()).limit(5)).scalars().all()
    last = session.execute(select(M.AccessAttestation).where(
        M.AccessAttestation.tenant_id == tenant,
        or_(M.AccessAttestation.countersign_required.is_(False), M.AccessAttestation.countersigned_at.is_not(None)))
        .order_by(func.coalesce(M.AccessAttestation.countersigned_at, M.AccessAttestation.attested_at).desc()).limit(1)).scalar_one_or_none()
    waiting = pending_attestation(session, tenant, now)
    last_at = effective_at(last) if last else None
    due_again = last_at + ATTEST_EVERY if last_at else None
    report = {
        "tenant": tenant,
        "window_days": since_days,
        "totals": {
            "subjects": len(principals), "privileged": sum(p["privileged"] for p in principals),
            "dormant": sum(p["dormant"] for p in principals), "suspended": sum(p["suspended"] for p in principals),
            "suspensions_unconfirmed": sum(p["suspension_confirmation"] in ("pending", "overdue") for p in principals),
            "suspensions_unconfirmed_overdue": sum(p["suspension_confirmation"] == "overdue" for p in principals),
            "break_glass_grants": len(grant_views), "break_glass_uses": sum(g["use_count"] for g in grant_views),
            "reviews_pending": sum(g["review"]["status"] in ("pending", "open") for g in grant_views),
            "reviews_overdue": sum(g["review"]["status"] == "overdue" for g in grant_views),
            "reviews_inappropriate": sum(g["review"]["outcome"] == "inappropriate" for g in grant_views),
        },
        "principals": principals,
        "break_glass": grant_views,
        "attestation": {
            "last_attested_at": _iso(last_at), "last_attested_by": last.attested_by if last else None,
            "last_countersigned_by": last.countersigned_by if last else None,
            "due_again_at": _iso(due_again), "overdue": due_again is None or now > due_again, "every_days": ATTEST_EVERY.days,
            "pending": ({"id": waiting.id, "signed_by": waiting.attested_by, "signed_at": _iso(waiting.attested_at),
                         "valid_until": _iso(waiting.attested_at + COUNTERSIGN_VALID),
                         "needs_role": needs_role(waiting.attested_by_roles)} if waiting else None),
            "recent": [attestation_view(a, now) for a in recent],
        },
        "limits": [
            "Roles are granted and removed in the identity provider. This register shows what was observed; it cannot remove a role there.",
            "A suspended subject is denied here at once, but must also be removed in the identity provider.",
            "Break-glass applies only to the actions flagged for emergency use in the policy matrix.",
            "Two people means two accounts. The service cannot tell whether two accounts belong to one person: whoever confirms a "
            "suspension or countersigns a sign-off states that they are a different person, and that statement is recorded.",
        ],
    }
    report["digest"] = digest(report)
    report["as_of"] = _iso(now)
    return report


def digest(report: dict[str, Any]) -> str:
    """Covers what is reviewed. The `attestation` block is left out: it says who signed what, not what there was to read, and a sign-off
    waiting for its second signature must not make the second person's digest differ from the first person's."""
    body = {k: v for k, v in report.items() if k not in ("digest", "as_of", "attestation")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def effective_at(a: M.AccessAttestation) -> datetime | None:
    """When the sign-off started to count: at once for one from before dual control, else when the second person signed."""
    return a.countersigned_at if a.countersign_required else a.attested_at


def lapsed_countersignatures(session: Session, tenant: str, now: datetime) -> int:
    """Sign-offs that needed the other role and were neither countersigned nor withdrawn before the 7 days ran out.

    One still inside the window is not counted: it can still be signed. A row from before dual control is not counted.
    """
    return session.execute(select(func.count()).select_from(M.AccessAttestation).where(
        M.AccessAttestation.tenant_id == tenant, M.AccessAttestation.countersign_required.is_(True),
        M.AccessAttestation.countersigned_at.is_(None), M.AccessAttestation.withdrawn_at.is_(None),
        M.AccessAttestation.attested_at < now - COUNTERSIGN_VALID)).scalar_one()


def attestation_state(a: M.AccessAttestation, now: datetime) -> str:
    if not a.countersign_required:
        return "signed"  # one person, before dual control: counted as it always was
    if a.countersigned_at is not None:
        return "countersigned"
    if a.withdrawn_at is not None:
        return "withdrawn"
    return "expired" if now > a.attested_at + COUNTERSIGN_VALID else "pending_countersignature"


def pending_attestation(session: Session, tenant: str, now: datetime) -> M.AccessAttestation | None:
    return session.execute(select(M.AccessAttestation).where(
        M.AccessAttestation.tenant_id == tenant, M.AccessAttestation.countersign_required.is_(True),
        M.AccessAttestation.countersigned_at.is_(None), M.AccessAttestation.withdrawn_at.is_(None),
        M.AccessAttestation.attested_at >= now - COUNTERSIGN_VALID)
        .order_by(M.AccessAttestation.attested_at.desc()).limit(1)).scalar_one_or_none()


def attestation_view(a: M.AccessAttestation, now: datetime) -> dict[str, Any]:
    state = attestation_state(a, now)
    return {
        "id": a.id, "state": state, "attested_by": a.attested_by, "attested_at": _iso(a.attested_at), "comment": a.note,
        "report_digest": a.report_digest, "counts": a.counts, "audit_seq": a.audit_seq,
        "valid_until": _iso(a.attested_at + COUNTERSIGN_VALID) if state == "pending_countersignature" else None,
        "needs_role": needs_role(a.attested_by_roles) if state == "pending_countersignature" else None,
        "countersigned_by": a.countersigned_by, "countersigned_at": _iso(a.countersigned_at),
        "countersigned_digest": a.countersigned_digest, "countersign_comment": a.countersign_note,
        "countersign_audit_seq": a.countersign_audit_seq,
        "same_report": (a.countersigned_digest == a.report_digest) if a.countersigned_digest else None,
        "withdrawn_by": a.withdrawn_by, "withdrawn_at": _iso(a.withdrawn_at),
    }


def _sign_off_blockers(session: Session, tenant: str, now: datetime) -> None:
    """Open items that must be dealt with before anyone signs a review off, first or second."""
    overdue = overdue_reviews(session, tenant, now)
    if overdue:
        raise _conflict(f"{overdue} break-glass review(s) are overdue; review them before signing off")
    unconfirmed = overdue_confirmations(session, tenant, now)
    if unconfirmed:
        raise _conflict(f"{unconfirmed} suspension(s) have not been confirmed by the other access role within "
                        f"{int(SUSPEND_CONFIRM_WITHIN.total_seconds() // 3600)} hours; confirm them before signing off")


def attest(session: Session, sink: SqlAuditSink, principal: PM.Principal, report_digest: str, note: str, now: datetime,
           correlation_id: str) -> M.AccessAttestation:
    """First of two signatures. It does not yet count as the review being signed off: someone in the other access role has to read
    the report and countersign within `COUNTERSIGN_VALID`."""
    _sign_off_blockers(session, principal.tenant_id, now)
    report = build_report(session, principal.tenant_id, now)
    if report["digest"] != report_digest:
        raise _conflict("the report has changed since it was read; read it again before signing off")
    if (waiting := pending_attestation(session, principal.tenant_id, now)) is not None:
        raise _conflict(f"a sign-off by {waiting.attested_by} is waiting for a countersignature until "
                        f"{(waiting.attested_at + COUNTERSIGN_VALID).isoformat()}; countersign it, or withdraw it to start again")
    t = report["totals"]
    counts = {k: t[k] for k in ("subjects", "privileged", "dormant", "suspended", "break_glass_grants", "break_glass_uses")}
    a = M.AccessAttestation(id=new_id("att"), tenant_id=principal.tenant_id, attested_by=principal.subject, attested_at=now,
                            report_digest=report_digest, counts=counts, note=note.strip(), countersign_required=True,
                            attested_by_roles=sorted(principal.roles & ACCESS_ADMINS))
    session.add(a)
    session.flush()
    a.audit_seq = _audit(sink, session, principal.subject, principal.tenant_id, "access.review.attest", correlation_id,
                         object_=f"attestation:{a.id}", purpose=PM.PRIVACY,
                         details={"report_digest": report_digest, "counts": counts, "stage": "first_signature",
                                  "countersign_by": (now + COUNTERSIGN_VALID).isoformat()})
    return a


def get_attestation(session: Session, tenant: str, attestation_id: str) -> M.AccessAttestation:
    a = session.get(M.AccessAttestation, attestation_id)
    if a is None or a.tenant_id != tenant:
        raise DomainError(ProblemCode.NOT_FOUND, "sign-off not found")
    return a


def countersign(session: Session, sink: SqlAuditSink, principal: PM.Principal, a: M.AccessAttestation, report_digest: str, note: str,
                now: datetime, correlation_id: str) -> M.AccessAttestation:
    """Second signature, by someone in the other access role who is not the first signer. They sign the report they read, which can be
    newer than the one the first person read: both digests are kept, and `same_report` says whether they matched. Only now does the
    review count as signed off. The route requires the caller to state that they are a different person from the first signer."""
    state = attestation_state(a, now)
    if state != "pending_countersignature":
        raise _conflict("this sign-off is not waiting for a countersignature" if state in ("countersigned", "signed", "withdrawn")
                        else "this sign-off was not countersigned in time; sign the report off again")
    if a.attested_by == principal.subject:
        raise _denied("a different person must countersign this sign-off")
    if not other_role_holder(a.attested_by_roles, principal.roles):
        raise _denied(f"this sign-off must be countersigned by someone holding the {needs_role(a.attested_by_roles)} role")
    _sign_off_blockers(session, principal.tenant_id, now)
    report = build_report(session, principal.tenant_id, now)
    if report["digest"] != report_digest:
        raise _conflict("the report has changed since it was read; read it again before countersigning")
    a.countersigned_by, a.countersigned_at, a.countersigned_digest = principal.subject, now, report_digest
    a.countersign_note = note.strip() or None
    session.flush()
    a.countersign_audit_seq = _audit(
        sink, session, principal.subject, principal.tenant_id, "access.review.countersign", correlation_id,
        object_=f"attestation:{a.id}", purpose=PM.PRIVACY,
        details={"attestation_id": a.id, "first_signed_by": a.attested_by, "first_report_digest": a.report_digest,
                 "report_digest": report_digest, "same_report": report_digest == a.report_digest, "distinct_person_attested": True})
    return a


def withdraw_attestation(session: Session, sink: SqlAuditSink, principal: PM.Principal, a: M.AccessAttestation, now: datetime,
                         correlation_id: str) -> M.AccessAttestation:
    """Either access administrator can withdraw a sign-off that is still waiting (its first signer because they changed their mind,
    the other because they disagree). Nothing counted, so nothing is undone; the review reads as it did before."""
    if attestation_state(a, now) != "pending_countersignature":
        raise _conflict("only a sign-off that is waiting for a countersignature can be withdrawn")
    a.withdrawn_by, a.withdrawn_at = principal.subject, now
    session.flush()
    _audit(sink, session, principal.subject, principal.tenant_id, "access.review.attest.withdraw", correlation_id,
           object_=f"attestation:{a.id}", purpose=PM.PRIVACY, details={"attestation_id": a.id, "first_signed_by": a.attested_by})
    return a
