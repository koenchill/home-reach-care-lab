"""SQL-backed audit sink. Append-only: this module exposes no update/delete. Use a database role without UPDATE/DELETE
on `audit_event` in production (see migration). On PostgreSQL appends are serialised by a transaction-level advisory lock, held until
the writer's transaction ends: the chain is one global sequence, so this is a ceiling on how many requests per second can write an
audit record, whatever the tenant (measure it: docs/load-testing.md)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from homereach.audit.chain import GENESIS, AuditRecord, Checkpoint, build_record, verify_extend
from homereach.security.keyring import KeyRing, as_ring

from .models import AuditEventRow

# The advisory-lock key for extending the audit chain (any fixed 64-bit number; nothing else in this application takes advisory locks).
CHAIN_LOCK_KEY = 0x4850_4155_4449_5401  # "HPAUDIT" and a version byte
CHAIN_LOCK_WAIT_MS = 3000  # the longest one request waits to extend the chain before it is refused with a 503
_FIELDS = ("kind", "actor", "tenant", "action", "object", "purpose", "result", "correlation_id", "causation_id", "details")


class SqlAuditSink:
    def __init__(self, key: bytes | KeyRing, lock_wait_ms: int = CHAIN_LOCK_WAIT_MS) -> None:
        self._key = as_ring(key, "audit")
        self._lock_wait_ms = max(1, int(lock_wait_ms))

    def append(self, session: Session, *, kind: str, actor: str, tenant: str, action: str, purpose: str, result: str,
               correlation_id: str, object: str | None = None, causation_id: str | None = None,  # noqa: A002
               details: dict[str, Any] | None = None) -> AuditRecord:
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            # One writer at a time extends the chain. Locking the head ROW (SELECT ... FOR UPDATE) does not do that: in READ COMMITTED
            # a waiter wakes on the same unchanged row, takes the same next sequence number and fails on the primary key (found by the
            # load harness: concurrent reads answered 409). The lock is released at commit or rollback, and the head is read by a
            # statement that starts after it is held, so it sees the previous writer's committed record.
            #
            # The wait is bounded. A request that waits holds a pooled connection and a worker thread; past a certain arrival rate
            # enough of them wait that the writer they are waiting for cannot get a thread to finish, and everything stalls until the
            # pool times out (measured: a collapse, not a slowdown). Giving up after `lock_wait_ms` answers 503 "storage temporarily
            # unavailable" (the existing OperationalError handler) and frees the thread, so the system sheds load and recovers.
            session.execute(text("SELECT set_config('lock_timeout', :ms, true)"), {"ms": str(self._lock_wait_ms)})
            session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": CHAIN_LOCK_KEY})
            session.execute(text("SET LOCAL lock_timeout TO DEFAULT"))  # the bound is for this wait only, not for the rest of the request
        head = session.execute(select(AuditEventRow).order_by(AuditEventRow.seq.desc()).limit(1)).scalars().first()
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
