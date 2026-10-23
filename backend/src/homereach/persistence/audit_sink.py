"""SQL-backed audit sink. Append-only: this module exposes no update/delete. Use a database role without UPDATE/DELETE
on `audit_event` in production (see migration). On PostgreSQL appends are serialised by a transaction-level advisory lock, held until
the writer's transaction ends: the chain is one global sequence, so this is a ceiling on how many requests per second can write an
audit record, whatever the tenant (measure it: docs/load-testing.md)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from homereach.audit.chain import GENESIS, AuditRecord, Checkpoint, build_record, verify_extend
from homereach.security.keyring import KeyRing, as_ring

from .models import AuditEventRow

# The advisory-lock key for extending the audit chain (any fixed 64-bit number; nothing else in this application takes advisory locks).
CHAIN_LOCK_KEY = 0x4850_4155_4449_5401  # "HPAUDIT" and a version byte
CHAIN_LOCK_WAIT_MS = 3000  # the longest one request waits to extend the chain before it is refused with a 503
LOCK_NOT_AVAILABLE = "55P03"  # PostgreSQL: lock_timeout elapsed. Any other error during the wait is a storage failure, not this.

log = logging.getLogger("homereach.audit")
# Seconds waited, and whether the wait gave up. The API counts these (observability); a sink with no observer still appends.
LockWaitObserver = Callable[[float, bool], None]
VERIFY_BATCH = 5000  # records read per query when the chain is verified; bounds memory, not the work
_FIELDS = ("kind", "actor", "tenant", "action", "object", "purpose", "result", "correlation_id", "causation_id", "details")
_COLUMN_NAMES = ("seq", "ts", *_FIELDS, "prev_hash", "hash")
_COLUMNS = (*(getattr(AuditEventRow, n) for n in _COLUMN_NAMES), AuditEventRow.key_id)  # plain columns, not entities: nothing for the session to keep


class SqlAuditSink:
    def __init__(self, key: bytes | KeyRing, lock_wait_ms: int = CHAIN_LOCK_WAIT_MS, verify_batch: int = VERIFY_BATCH,
                 on_lock_wait: LockWaitObserver | None = None) -> None:
        self._key = as_ring(key, "audit")
        self._lock_wait_ms = max(1, int(lock_wait_ms))
        self._verify_batch = max(1, int(verify_batch))
        self._on_lock_wait = on_lock_wait

    def watch_lock_waits(self, observer: LockWaitObserver) -> None:
        """Count waits from here on. Set once, at startup, after the metrics exist."""
        self._on_lock_wait = observer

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
            self._wait_for_chain_lock(session)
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

    def _wait_for_chain_lock(self, session: Session) -> None:
        """Take the chain lock, or give up after `lock_wait_ms`. The bound is for this wait only: it is reset before the rest of the
        request runs. A timeout is reported and re-raised, so the caller still answers 503; a different database error is re-raised
        without being reported as a timeout."""
        session.execute(text("SELECT set_config('lock_timeout', :ms, true)"), {"ms": str(self._lock_wait_ms)})
        began = time.monotonic()
        try:
            session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": CHAIN_LOCK_KEY})
        except OperationalError as exc:
            waited = time.monotonic() - began
            if getattr(getattr(exc, "orig", None), "sqlstate", None) == LOCK_NOT_AVAILABLE:
                self._report_lock_wait(waited, timed_out=True)
                log.warning("audit chain lock not acquired within %sms", self._lock_wait_ms)
            raise
        self._report_lock_wait(time.monotonic() - began, timed_out=False)
        session.execute(text("SET LOCAL lock_timeout TO DEFAULT"))  # later statements in the request stay unbounded, as before

    def _report_lock_wait(self, seconds: float, *, timed_out: bool) -> None:
        if self._on_lock_wait is None:
            return
        try:
            self._on_lock_wait(seconds, timed_out)
        except Exception as exc:  # counting a wait must not turn a successful append into a failure
            log.error("audit chain lock wait was not recorded (%s)", type(exc).__name__)

    def verify(self, session: Session) -> int | None:
        return self.verify_since(session, Checkpoint())[0]

    def checkpoint_at(self, session: Session, seq: int) -> Checkpoint | None:
        """The checkpoint a verification that reached `seq` would hold, rebuilt from the record itself (its hash, and its key's rank:
        a chain only moves forward through the ring, so the newest rank seen is the last record's). None when there is no such record
        or its key is not in the ring. `seq` 0 is the start of the chain."""
        if seq <= 0:
            return Checkpoint()
        row = session.execute(select(AuditEventRow.hash, AuditEventRow.key_id).where(AuditEventRow.seq == seq)).first()
        if row is None:
            return None
        rank = self._key.rank(row[1] or "")
        return None if rank < 0 else Checkpoint(seq, row[0], rank)

    def verify_since(self, session: Session, after: Checkpoint) -> tuple[int | None, Checkpoint]:
        """Verify only the records written after `after` (a full pass when it is the default). Returns the new checkpoint.

        The chain is read in batches of `verify_batch` records, each continuing from the checkpoint the one before reached, so the
        memory needed does not grow with the length of the chain (a full pass used to hold every record twice). The answer is the same as
        for one pass: the first bad record, and, when there is one, the checkpoint the check started from. A record deleted at the edge of
        a batch is still seen, because the next batch must begin at the next sequence number."""
        cp = after
        while True:
            rows = session.execute(
                select(*_COLUMNS).where(AuditEventRow.seq > cp.seq).order_by(AuditEventRow.seq).limit(self._verify_batch)
            ).all()
            if not rows:
                return None, cp
            recs = [AuditRecord(**dict(zip(_COLUMN_NAMES, r[:-1], strict=True)), key_id=r[-1] or "") for r in rows]
            bad, cp = verify_extend(recs, self._key, cp)
            if bad is not None:
                return bad, after
            if len(rows) < self._verify_batch:
                return None, cp
