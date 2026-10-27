"""Versioned evidence store (flowchart: Worker -> Store).

Each version hashes its body together with the previous version's hash. The body is the same allowlist as the change
feed. A remote document store, and write access to a real scheduler, stay behind H4.2. This table is the store the
worker writes in this repository.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from homereach.persistence.models import EvidenceRecord

from .cdc import canonical_hash, capture, scrub


def digest(prev_hash: str, body: dict, version: int) -> str:
    return canonical_hash({"prev": prev_hash, "version": version, "body": body})


def put(session: Session, tenant_id: str, subject_type: str, subject_id: str, body: dict, actor: str,
        now: datetime) -> EvidenceRecord:
    """Append the next version and capture it for the analytical store. Does not update an earlier version."""
    clean = scrub(body)
    prev = session.execute(
        select(EvidenceRecord).where(
            EvidenceRecord.tenant_id == tenant_id, EvidenceRecord.subject_type == subject_type,
            EvidenceRecord.subject_id == subject_id,
        ).order_by(EvidenceRecord.version.desc()).limit(1)
    ).scalars().first()
    version = 1 if prev is None else prev.version + 1
    prev_hash = "" if prev is None else prev.content_hash
    content_hash = digest(prev_hash, clean, version)
    row = EvidenceRecord(
        id=f"ev-{subject_id}-{version}"[:64], tenant_id=tenant_id, subject_type=subject_type, subject_id=subject_id,
        version=version, body=clean, content_hash=content_hash, prev_hash=prev_hash, recorded_at=now, actor=actor,
    )
    session.add(row)
    capture(session, tenant_id, origin="evidence", entity=subject_type, entity_id=subject_id, occurred_at=now,
            payload={**clean, "version": version, "content_hash": content_hash})
    return row
