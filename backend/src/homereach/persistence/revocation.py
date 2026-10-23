"""Back-channel logout store (ID-1). Shared by every API instance, unlike the in-memory set on the development token.

The identity provider posts a logout token when a session ends. We keep the session id, or the subject when the provider
does not name a session, until an access token issued before that logout would have expired anyway. The logout token's own
id is kept so the same token cannot be accepted twice. Nothing here is tenant data, and the logout token itself is not stored.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from . import models as M

KINDS = frozenset({"sid", "sub"})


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
    row = session.get(M.SessionRevocation, (kind, value))
    if row is None:
        session.add(M.SessionRevocation(kind=kind, value=value, expires_at=hold_until))
    elif row.expires_at < hold_until:
        row.expires_at = hold_until
    session.flush()
    return "accepted"


def blocks(session: Session, subject: str, idp_sid: str | None, now: datetime) -> bool:
    """True when this subject, or this provider session, was ended and the row has not expired.

    A logout-token id is not a session. Matching is by kind, so a subject that happens to equal some token id is not ended.
    """
    clauses = [(M.SessionRevocation.kind == "sub") & (M.SessionRevocation.value == subject)]
    if idp_sid:
        clauses.append((M.SessionRevocation.kind == "sid") & (M.SessionRevocation.value == idp_sid))
    found = session.execute(
        select(M.SessionRevocation.kind).where(M.SessionRevocation.expires_at > now, or_(*clauses)).limit(1),
    ).first()
    return found is not None
