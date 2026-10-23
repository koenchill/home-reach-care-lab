"""Ending a session (ID-1).

Back-channel logout: the identity provider posts a logout token. The signature is the credential, so that route is not
behind a bearer token. With no client id configured the address does not exist (404). A rejected token gets the same
answer whatever was wrong, and the token is not logged or returned.

Staff sign-out: the browser posts the access token it is dropping. That route is authenticated. It ends that token on
every API instance, and the provider session when the token carries one. It does not need a client id.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException

from homereach.domain.errors import DomainError, ProblemCode
from homereach.persistence import revocation

from .auth import HmacIdentity
from .context import Ctx, open_ctx
from .guards import envelope
from .oidc import MAX_TOKEN_CHARS, OidcIdentity, Reject

log = logging.getLogger("homereach.identity")
router = APIRouter(prefix="/api/v1", tags=["identity"])


def _rejected(request: Request, reason: str) -> JSONResponse:
    log.info("backchannel logout rejected: %s", reason)
    request.app.state.metrics.backchannel_logouts.inc(result="rejected")
    rid = getattr(request.state, "request_id", "req-unknown")
    return JSONResponse(envelope(ProblemCode.VALIDATION_ERROR, "logout token rejected", rid), status_code=400)


@router.post(
    "/oidc/backchannel-logout",
    status_code=200,
    response_class=Response,
    responses={
        200: {"description": "The session is ended. Empty body."},
        400: {"description": "The logout token was rejected. The body does not say why."},
        404: {"description": "Back-channel logout is off (no client id, or identity is not oidc)."},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/x-www-form-urlencoded": {
                    "schema": {
                        "type": "object",
                        "required": ["logout_token"],
                        "properties": {"logout_token": {"type": "string", "maxLength": MAX_TOKEN_CHARS}},
                    },
                },
            },
        },
    },
)
def backchannel_logout(request: Request) -> Response:
    st = request.app.state
    settings, ident = st.settings, st.identity
    if settings.identity != "oidc" or not settings.oidc_client_id.strip() or not isinstance(ident, OidcIdentity):
        raise HTTPException(status_code=404)
    raw = getattr(request.state, "form_body", b"")
    if not isinstance(raw, bytes):
        raw = b""
    try:
        fields = parse_qs(raw.decode("utf-8"), keep_blank_values=True, max_num_fields=8)
    except (UnicodeDecodeError, ValueError):
        return _rejected(request, "bad_body")
    got = fields.get("logout_token", [])
    if len(got) != 1 or not got[0] or len(got[0]) > MAX_TOKEN_CHARS:
        return _rejected(request, "bad_body")
    try:
        notice = ident.logout_notice(got[0], settings.oidc_client_id)
    except Reject as r:
        return _rejected(request, r.reason)
    now = st.clock()
    if notice.session_id:
        kind, value = "sid", notice.session_id
    elif notice.subject:
        kind, value = "sub", notice.subject
    else:
        return _rejected(request, "no_session")
    hold = now + timedelta(seconds=ident.config.max_token_lifetime_seconds)
    try:
        with st.session_factory() as session:
            outcome = revocation.record(
                session, jti=notice.jti, jti_until=datetime.fromtimestamp(notice.expires_at, UTC),
                kind=kind, value=value, hold_until=hold, now=now,
            )
            session.commit()
    except IntegrityError:
        outcome = "replay"  # another instance accepted this token id first
    if outcome == "replay":
        return _rejected(request, "replay")
    st.metrics.backchannel_logouts.inc(result="accepted")
    return Response(status_code=200)


CtxDep = Annotated[Ctx, Depends(open_ctx)]


@router.post(
    "/session/end",
    status_code=204,
    response_class=Response,
    responses={
        204: {"description": "This access token is ended. Empty body. A token that was already ended answers the same."},
        401: {"description": "No acceptable access token."},
        403: {"description": "Only a person can end their session."},
    },
)
def end_session(ctx: CtxDep) -> Response:
    """The browser calls this while it still holds the access token, then drops it.

    Does not go through the role matrix: a person with no mapped role, and a person who is suspended, can still end the
    token they are holding. A repeat does not write the audit chain again. The token, its id and the session id are not
    logged or returned.
    """
    principal = ctx.principal
    if principal.kind != "human":
        raise DomainError(ProblemCode.AUTHORIZATION_DENIED, "only a person can end their session")
    scope = _end_presented_token(ctx)
    if scope is None:
        return Response(status_code=204)
    ctx.app_state.audit_sink.append(
        ctx.session, kind="auth", actor=ctx.actor, tenant=ctx.tenant, action="session.end", purpose="sign-out",
        result=scope, correlation_id=ctx.correlation_id, details={"scope": scope},
    )
    return Response(status_code=204)


def _end_presented_token(ctx: Ctx) -> str | None:
    """Record the end, and return what was ended (`session`, `token`, `subject`, `local_only`). None means already ended."""
    ident = ctx.app_state.identity
    principal = ctx.principal
    if isinstance(ident, OidcIdentity):
        token_id, sid = principal.idp_jti, principal.idp_sid
        if revocation.blocks(ctx.session, principal.subject, sid, ctx.now, token_id):
            return None
        if not token_id and not sid:
            return "local_only"
        hold = ctx.now + timedelta(seconds=ident.config.max_token_lifetime_seconds)
        revocation.end_access(ctx.session, token_id=token_id, sid=sid, hold_until=hold, now=ctx.now)
        return "session" if sid else "token"
    if isinstance(ident, HmacIdentity):
        key = principal.idp_jti or principal.subject
        if key in ident.revoked:
            return None
        ident.revoked.add(key)
        return "token" if principal.idp_jti else "subject"
    return "local_only"
