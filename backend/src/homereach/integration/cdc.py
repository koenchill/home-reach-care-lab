"""Application change feed and the governed analytical store (INT-4).

This is not a database log reader and not a hosted warehouse. A state change, an evidence version or a notice is appended
to `change_feed` in the same transaction. `publish` copies unpublished rows into `analytical_fact`. Science reads that
export. It does not query the scheduling tables. The lag is how old the oldest unpublished change is.

Payloads are an allowlist of codes and identifiers. A rationale, a note or any other free text is dropped, not stored.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from homereach.persistence.models import AnalyticalFact, Appointment, ChangeFeed, Referral

_TOKEN = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
ALLOWED = frozenset({
    "from_state", "to_state", "command", "referral_id", "clinician_id", "patient_ref", "appointment_id",
    "kind", "version", "external_id", "source_version", "delivery_status", "change_seq", "subject_type", "content_hash",
    "travel_minutes",
})


def scrub(payload: dict) -> dict:
    """Keep codes and identifiers. Drop everything else, including text that merely looks clinical."""
    out: dict = {}
    for key, value in payload.items():
        if key not in ALLOWED or isinstance(value, bool) or value is None:
            continue
        if isinstance(value, int):
            out[key] = value
        elif isinstance(value, str) and _TOKEN.match(value):
            out[key] = value
    return out


def canonical_hash(payload: dict) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _next_seq(session: Session, tenant_id: str) -> int:
    current = session.execute(
        select(ChangeFeed.seq).where(ChangeFeed.tenant_id == tenant_id).order_by(ChangeFeed.seq.desc()).limit(1)
    ).scalar()
    return (current or 0) + 1


def capture(session: Session, tenant_id: str, *, origin: str, entity: str, entity_id: str, occurred_at: datetime,
            payload: dict) -> ChangeFeed:
    """Append one change. The caller is already inside the transaction that made the change."""
    clean = scrub(payload)
    row = ChangeFeed(
        id=_new_id("cf"), tenant_id=tenant_id, seq=_next_seq(session, tenant_id), origin=origin, entity=entity,
        entity_id=entity_id, occurred_at=occurred_at, payload=clean, content_hash=canonical_hash(clean),
    )
    session.add(row)
    return row


def _enrich(session: Session, row: ChangeFeed) -> dict:
    """Copy patient and referral identifiers onto the published fact so a dataset does not read the scheduling tables later."""
    payload = dict(row.payload)
    if row.entity == "appointment":
        appt = session.get(Appointment, row.entity_id)
        if appt is not None:
            payload.setdefault("referral_id", appt.referral_id)
            if appt.travel_minutes is not None:
                payload["travel_minutes"] = appt.travel_minutes
            ref = session.get(Referral, appt.referral_id)
            if ref is not None:
                payload.setdefault("patient_ref", ref.patient_ref)
    elif row.entity == "referral":
        ref = session.get(Referral, row.entity_id)
        if ref is not None:
            payload.setdefault("patient_ref", ref.patient_ref)
    return scrub(payload)


def publish(session: Session, tenant_id: str, now: datetime, limit: int = 100) -> int:
    """Copy unpublished changes into the analytical store. The same change id is never inserted twice."""
    existing = select(AnalyticalFact.id).where(AnalyticalFact.tenant_id == tenant_id)
    rows = session.execute(
        select(ChangeFeed).where(ChangeFeed.tenant_id == tenant_id, ChangeFeed.id.not_in(existing))
        .order_by(ChangeFeed.seq).limit(limit)
    ).scalars().all()
    for row in rows:
        payload = _enrich(session, row)
        session.add(AnalyticalFact(
            id=row.id, tenant_id=row.tenant_id, seq=row.seq, origin=row.origin, entity=row.entity,
            entity_id=row.entity_id, occurred_at=row.occurred_at, payload=payload, content_hash=canonical_hash(payload),
            published_at=now,
        ))
    return len(rows)


def unpublished(session: Session, tenant_id: str) -> tuple[int, datetime | None]:
    """How many changes are not in the analytical store yet, and when the oldest of them happened."""
    existing = select(AnalyticalFact.id).where(AnalyticalFact.tenant_id == tenant_id)
    rows = session.execute(
        select(ChangeFeed.occurred_at).where(ChangeFeed.tenant_id == tenant_id, ChangeFeed.id.not_in(existing))
        .order_by(ChangeFeed.occurred_at)
    ).scalars().all()
    if not rows:
        return 0, None
    return len(rows), rows[0]


def export_facts(session: Session, tenant_id: str) -> list[dict]:
    """The analytical store as plain records. Scheduling columns are not on this shape."""
    rows = session.execute(
        select(AnalyticalFact).where(AnalyticalFact.tenant_id == tenant_id).order_by(AnalyticalFact.seq)
    ).scalars().all()
    out = []
    for row in rows:
        item = {
            "origin": row.origin, "entity": row.entity, "entity_id": row.entity_id,
            "occurred_at": row.occurred_at.isoformat(), "seq": row.seq,
        }
        item.update(row.payload)
        out.append(item)
    return out
