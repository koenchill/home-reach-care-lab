"""Per-request context: identity, tenant-scoped transaction, authorization + audit helpers, idempotency, rate limits."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from homereach.domain.errors import DomainError, ProblemCode
from homereach.persistence import access, disclosures, revocation
from homereach.persistence.audit_sink import SqlAuditSink
from homereach.persistence.db import tenant_session
from homereach.persistence.models import IdempotencyReceipt
from homereach.policy import Decision, Principal, Resource, authorize

from .oidc import OidcIdentity

KEY_RE = re.compile(r"^[A-Za-z0-9-]{12,80}$")
READ_ACTIONS_AUDITED_AS_EXPORT = {"export.downtime_schedule"}


@dataclass
class Ctx:
    request: Request
    session: Session
    principal: Principal
    now: datetime
    correlation_id: str

    @property
    def app_state(self) -> Any:
        return self.request.app.state

    @property
    def tenant(self) -> str:
        return self.principal.tenant_id

    @property
    def actor(self) -> str:
        return self.principal.subject

    @property
    def role(self) -> str:
        """The single role used for state-machine actor checks (first role that the matrix accepts is validated separately)."""
        return sorted(self.principal.roles)[0]

    def role_for(self, allowed: frozenset[str] | set[str]) -> str:
        hit = sorted(self.principal.roles & set(allowed))
        return hit[0] if hit else sorted(self.principal.roles)[0]

    def authorize(self, action: str, resource: Resource | None, purpose: str, kind: str | None = None,
                  details: dict | None = None) -> Decision:
        sink: SqlAuditSink = self.app_state.audit_sink
        try:
            decision = authorize(self.principal, action, resource, purpose, self.now, self.correlation_id)
        except DomainError as e:
            # Denials are audited in their own transaction so they survive the request rollback. The request's transaction ends
            # first: a first-seen or role-change record holds the audit chain's lock until then, and this one would wait for it.
            self.session.rollback()
            with tenant_session(self.app_state.session_factory, self.principal.tenant_id) as s:
                access.enrich(s, sink, self.principal, self.now, self.correlation_id)  # who asked is kept, not only that it was refused
                sink.append(s, kind="auth", actor=self.actor, tenant=self.tenant, action=action, purpose=purpose,
                            result=e.details.get("audit", {}).get("result", "deny"), correlation_id=self.correlation_id,
                            object=f"{resource.kind}:{resource.id}" if resource else None)
            raise
        k = kind or ("export" if action in READ_ACTIONS_AUDITED_AS_EXPORT else "read" if action.endswith((".read", ".list")) else "decision")
        if decision.audit["result"] == "allow:emergency":
            # Break-glass was needed for this action (ID-4): its own kind in the chain, tied to the grant, counted on the grant.
            grant_id = decision.audit.get("emergency_grant_id", "")
            k = "emergency_access"
            details = {**(details or {}), "grant_id": grant_id, "post_use_review_required": True}
            if grant_id:
                access.record_use(self.session, grant_id, self.now)
            self.app_state.metrics.break_glass_uses.inc()
            patient = disclosures.patient_of(self.session, self.tenant, resource.kind, resource.id) if resource else None
            if patient is not None:
                disclosures.record(self.session, tenant_id=self.tenant, patient_ref=patient, disclosed_to=disclosures.EMERGENCY,
                                   purpose=purpose, by=self.actor, at=self.now)
        sink.append(self.session, kind=k, actor=self.actor, tenant=self.tenant, action=action, purpose=purpose,
                    result=decision.audit["result"], correlation_id=self.correlation_id,
                    object=decision.audit.get("object"), details=details)
        return decision

    def rate_limit(self, bucket: str, limit: int) -> None:
        wait = self.app_state.limiter.check(self.tenant, self.actor, bucket, limit)
        if wait is not None:
            raise DomainError(ProblemCode.RATE_LIMITED, "rate limit exceeded", {"retry_after": wait})

    def run_idempotent(self, key: str | None, route_tag: str, body: dict, fn: Callable[[], tuple[int, dict]]) -> tuple[int, dict]:
        """Scoped per tenant+user. Same key+payload returns the ORIGINAL result (replayed=true) with no second effect.
        A different payload under the same key is a 409. Receipts expire (default 48h); a replay after expiry is a new command."""
        if key is None or not KEY_RE.match(key):
            raise DomainError(ProblemCode.VALIDATION_ERROR, "Idempotency-Key header must be 12-80 letters, digits or hyphens")
        digest = hashlib.sha256(json.dumps([route_tag, body], sort_keys=True, default=str).encode()).hexdigest()
        rec = self.session.get(IdempotencyReceipt, (self.tenant, self.actor, key))
        if rec is not None and rec.expires_at > self.now:
            if rec.request_hash != digest:
                raise DomainError(ProblemCode.IDEMPOTENCY_KEY_REUSE, "Idempotency-Key was used with a different payload")
            return rec.status_code, {**rec.response, "replayed": True}
        if rec is not None:
            self.session.delete(rec)
            self.session.flush()
        status, response = fn()
        self.session.add(IdempotencyReceipt(
            tenant_id=self.tenant, subject=self.actor, key=key, request_hash=digest, status_code=status, response=response,
            created_at=self.now, expires_at=self.now + timedelta(hours=self.app_state.settings.idempotency_ttl_hours)))
        return status, {**response, "replayed": False}


def correlation_id(headers, request_id: str) -> str:
    """Prefer an explicit correlation id. Otherwise a valid W3C trace id. Otherwise the request id.
    A bad header is ignored. This does not export the span."""
    from homereach.observability.context import parse_traceparent

    named = headers.get("x-correlation-id")
    if _correlation_ok(named):
        return named
    parsed = parse_traceparent(headers.get("traceparent") or "")
    if parsed is not None and _correlation_ok(parsed[0]):
        return parsed[0]
    return request_id


def _correlation_ok(value: str | None) -> bool:
    return value is not None and len(value) <= 64 and re.match(r"^[A-Za-z0-9._-]+$", value) is not None


def open_ctx(request: Request) -> Iterator[Ctx]:
    """FastAPI dependency: authenticate, then run the request inside a tenant-scoped transaction.

    Use it as `CtxDep`. Its function scope commits before the response is sent, so a success is never answered for a change that
    then fails to commit."""
    st = request.app.state
    principal = st.identity.authenticate(request.headers.get("authorization"))
    corr = correlation_id(request.headers, request.state.request_id)
    now = st.clock()
    with tenant_session(st.session_factory, principal.tenant_id) as s:
        # Register the subject, apply a local suspension and attach any break-glass grant in force (ID-4).
        principal = access.enrich(s, st.audit_sink, principal, now, corr)
        if _ended_at_provider(st, principal, s, now):
            principal = replace(principal, session_revoked=True)
        if isinstance(st.identity, OidcIdentity):
            # One outcome per verified token: a session that was ended is not counted as accepted.
            st.metrics.identity_authentications.inc(result="revoked" if principal.session_revoked else "accepted")
        yield Ctx(request, s, principal, now, corr)


CtxDep = Annotated[Ctx, Depends(open_ctx, scope="function")]


def _ended_at_provider(st: Any, principal: Principal, session: Session, now: datetime) -> bool:
    """Whether this OIDC session or access token was ended (back-channel logout or staff sign-out).

    Looked up for every human OIDC token, including when back-channel logout is off, because sign-out writes the same
    table. The development token does not consult it. The row is deployment-wide: the same session is ended on every instance.
    """
    if principal.kind != "human" or not isinstance(st.identity, OidcIdentity):
        return False
    return revocation.blocks(session, principal.subject, principal.idp_sid, now, principal.idp_jti)
