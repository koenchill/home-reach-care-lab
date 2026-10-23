"""Back-channel logout (ID-1). The identity provider calls this; the browser does not.

OpenID Connect Back-Channel Logout 1.0: a form post carrying `logout_token`. The signature is the credential, so the route
is not behind a bearer token. With no client id configured the address does not exist (404), and the development token
never reaches it. A rejected token gets the same answer whatever was wrong, and the token is not logged or returned.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException

from homereach.domain.errors import ProblemCode
from homereach.persistence import revocation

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
