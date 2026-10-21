"""SQL-backed audit sink. Append-only: this module exposes no update/delete. Use a database role without UPDATE/DELETE
on `audit_event` in production (see migration). Chain head is read under a row lock on PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from homereach.audit.chain import GENESIS, AuditRecord, Checkpoint, build_record, verify_extend
from homereach.security.keyring import KeyRing, as_ring

from .models import AuditEventRow

_FIELDS = ("kind", "actor", "tenant", "action", "object", "purpose", "result", "correlation_id", "causation_id", "details")


class SqlAuditSink:
    def __init__(self, key: bytes | KeyRing) -> None:
        self._key = as_ring(key, "audit")

    def append(self, session: Session, *, kind: str, actor: str, tenant: str, action: str, purpose: str, result: str,
               correlation_id: str, object: str | None = None, causation_id: str | None = None,  # noqa: A002
               details: dict[str, Any] | None = None) -> AuditRecord:
        stmt = select(AuditEventRow).order_by(AuditEventRow.seq.desc()).limit(1)
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        head = session.execute(stmt).scalars().first()
        prev = head.hash if head else GENESIS
        seq = (head.seq if head else 0) + 1
        rec = build_record(
            self._key, seq, prev, datetime.now(UTC).isoformat(),
            dict(kind=kind, actor=actor, tenant=tenant, action=action, object=object, purpose=purpose, result=result,
                 correlation_id=correlation_id, causation_id=causation_id, details=details or {}),
        )
        session.add(AuditEventRow(**{f: getattr(rec, f) for f in ("seq", "ts", *_FIELDS, "prev_hash", "hash")}, key_id=rec.key_id or None))
        session.flush()
        return rec

    def verify(self, session: Session) -> int | None:
        return self.verify_since(session, Checkpoint())[0]

    def verify_since(self, session: Session, after: Checkpoint) -> tuple[int | None, Checkpoint]:
        """Verify only the records written after `after` (a full pass when it is the default). Returns the new checkpoint."""
        rows = session.execute(select(AuditEventRow).where(AuditEventRow.seq > after.seq).order_by(AuditEventRow.seq)).scalars().all()
        recs = [AuditRecord(**{f: getattr(r, f) for f in ("seq", "ts", *_FIELDS, "prev_hash", "hash")}, key_id=r.key_id or "") for r in rows]
        return verify_extend(recs, self._key, after)
