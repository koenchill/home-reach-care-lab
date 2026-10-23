"""Session revocation store (ID-1). Shared by every API instance, unlike the in-memory set on the development token.

Two writers. The identity provider posts a logout token when a session ends: we keep the session id, or the subject when
the provider does not name a session. The person signing out of this application ends the access token they presented,
and the provider session when that token names one. Either way the row lasts until an access token issued before the
logout would have expired anyway. The logout token's own id is kept so the same token cannot be accepted twice, and that
id is not treated as a session. Nothing here is tenant data, and neither token is stored.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from . import models as M

KINDS = frozenset({"sid", "sub"})  # what a logout token may name
TOKEN_KIND = "tok"  # one access token's id, written by staff sign-out, never by a logout token


def record(
    session: Session, *, jti: str, jti_until: datetime, kind: str, value: str, hold_until: datetime, now: datetime,
) -> str:
    """Remember a logout. Returns `accepted` or `replay`.

    The session row is held until `hold_until` (the longest an access token may live), which is longer than the logout
    token itself: the logout token expires in minutes, and the access token it is ending may still be presented after that.
    Expired rows are removed here, on the next logout, not on the read path.
    """
    if kind not in KINDS:
        raise ValueError("revocation kind must be sid or sub")
    session.execute(delete(M.SessionRevocation).where(M.SessionRevocation.expires_at <= now))
    existing = session.get(M.SessionRevocation, ("jti", jti))
    if existing is not None and existing.expires_at > now:
        return "replay"
    if existing is not None:
        session.delete(existing)
        session.flush()
    session.add(M.SessionRevocation(kind="jti", value=jti, expires_at=jti_until))
    _hold(session, kind, value, hold_until)
    session.flush()
    return "accepted"


def end_access(
    session: Session, *, token_id: str | None, sid: str | None, hold_until: datetime, now: datetime,
) -> None:
    """End this access token, and this provider session when the token named one.

    Staff sign-out has no logout token to replay-protect. Calling it again only extends the hold. A subject is never
    written here: ending every session for the person is the provider's logout token with no session id.
    """
    if not token_id and not sid:
        raise ValueError("nothing to end")
    session.execute(delete(M.SessionRevocation).where(M.SessionRevocation.expires_at <= now))
    if token_id:
        _hold(session, TOKEN_KIND, token_id, hold_until)
    if sid:
        _hold(session, "sid", sid, hold_until)
    session.flush()


def _hold(session: Session, kind: str, value: str, hold_until: datetime) -> None:
    row = session.get(M.SessionRevocation, (kind, value))
    if row is None:
        session.add(M.SessionRevocation(kind=kind, value=value, expires_at=hold_until))
    elif row.expires_at < hold_until:
        row.expires_at = hold_until


def blocks(
    session: Session, subject: str, idp_sid: str | None, now: datetime, token_id: str | None = None,
) -> bool:
    """True when this subject, this provider session, or this access token was ended and the row has not expired.

    A logout-token id is not a session. Matching is by kind, so a subject that happens to equal some token id is not ended.
    """
    clauses = [(M.SessionRevocation.kind == "sub") & (M.SessionRevocation.value == subject)]
    if idp_sid:
        clauses.append((M.SessionRevocation.kind == "sid") & (M.SessionRevocation.value == idp_sid))
    if token_id:
        clauses.append((M.SessionRevocation.kind == TOKEN_KIND) & (M.SessionRevocation.value == token_id))
    found = session.execute(
        select(M.SessionRevocation.kind).where(M.SessionRevocation.expires_at > now, or_(*clauses)).limit(1),
    ).first()
    return found is not None
