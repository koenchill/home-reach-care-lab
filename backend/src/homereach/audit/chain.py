"""Tamper-evident, append-only audit log (doc section 18, gap #42).

Each record is chained: hash = HMAC(key, prev_hash + canonical(record)). The public interface only appends; ordinary
app/operator roles have no update/delete path. `verify()` detects any alteration, deletion or reordering.
Details are redacted before they are written: no raw clinical text enters the audit store.
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from homereach.observability.redaction import redact
from homereach.security.keyring import KeyRing, as_ring

GENESIS = "0" * 64
REQUIRED_EVENT_KINDS = (
    "read", "export", "score_display", "decision", "override", "emergency_access", "policy_change", "worker_event", "auth",
)


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    ts: str
    kind: str
    actor: str
    tenant: str
    action: str
    object: str | None
    purpose: str
    result: str
    correlation_id: str
    causation_id: str | None
    details: dict[str, Any]
    prev_hash: str
    hash: str
    key_id: str = ""  # which key sealed this record (ID-2). Part of the sealed body when set; empty for the single unnamed key.


def _canonical(d: dict[str, Any]) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), default=str).encode()


def build_record(key: bytes | KeyRing, seq: int, prev_hash: str, ts: str, fields: dict[str, Any]) -> AuditRecord:
    """Shared by the in-memory log and the SQL sink so both produce verifiable, identical chains."""
    ring = as_ring(key, "audit")
    body = {"seq": seq, "ts": ts, **fields, "details": redact(fields.get("details") or {}), "prev_hash": prev_hash}
    if ring.active_id:  # left out when empty, so records sealed before key ids existed keep verifying
        body["key_id"] = ring.active_id
    digest = ring.mac(ring.active_id, prev_hash.encode() + _canonical(body))
    return AuditRecord(**body, hash=digest)


class AuditLog:
    def __init__(self, key: bytes | KeyRing, clock: Any = None) -> None:
        if not key:
            raise ValueError("audit key required")
        self._key = as_ring(key, "audit")
        self._records: list[AuditRecord] = []
        self._lock = threading.Lock()
        self._clock = clock or (lambda: datetime.now(UTC))

    def append(
        self,
        kind: str,
        actor: str,
        tenant: str,
        action: str,
        purpose: str,
        result: str,
        correlation_id: str,
        object: str | None = None,  # noqa: A002
        causation_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> AuditRecord:
        with self._lock:
            prev = self._records[-1].hash if self._records else GENESIS
            body = {
                "seq": len(self._records) + 1,
                "ts": self._clock().isoformat(),
                "kind": kind,
                "actor": actor,
                "tenant": tenant,
                "action": action,
                "object": object,
                "purpose": purpose,
                "result": result,
                "correlation_id": correlation_id,
                "causation_id": causation_id,
                "details": redact(details or {}),
                "prev_hash": prev,
            }
            if self._key.active_id:
                body["key_id"] = self._key.active_id
            digest = self._key.mac(self._key.active_id, prev.encode() + _canonical(body))
            rec = AuditRecord(**body, hash=digest)
            self._records.append(rec)
            return rec

    @property
    def records(self) -> tuple[AuditRecord, ...]:
        return tuple(self._records)

    def verify(self) -> int | None:
        """Return None if intact, else the seq of the first inconsistent record."""
        return verify_records(self._records, self._key)

    def by_correlation(self, correlation_id: str) -> list[AuditRecord]:
        return [r for r in self._records if r.correlation_id == correlation_id]


def verify_records(records: list[AuditRecord], key: bytes | KeyRing) -> int | None:
    """None if intact, else the seq of the first bad record. A record sealed by a key the ring does not hold fails, and so does
    one that goes back to an older key after a newer key has been used (a chain only moves forward through the ring)."""
    return verify_extend(records, key, Checkpoint())[0]


@dataclass(frozen=True)
class Checkpoint:
    """How far a chain has been verified: the last sequence number, its hash and the newest key rank seen. The default is the start."""

    seq: int = 0
    hash: str = GENESIS
    rank: int = -1


def verify_extend(records: list[AuditRecord], key: bytes | KeyRing, after: Checkpoint) -> tuple[int | None, Checkpoint]:
    """Verify `records`, which must be the records that follow `after`, and return (first bad seq or None, the new checkpoint).
    This is how a long chain is checked cheaply on a schedule. It trusts `after`, so a periodic full pass from the start is still needed
    to catch an edit to an old record."""
    ring = as_ring(key, "audit")
    prev, newest, last = after.hash, after.rank, after.seq
    for i, r in enumerate(records, start=after.seq + 1):
        body = asdict(r)
        stored = body.pop("hash")
        if not body["key_id"]:
            del body["key_id"]
        if r.seq != i or r.prev_hash != prev:
            return r.seq, after
        rank = ring.rank(r.key_id)
        if rank < 0 or rank < newest:
            return r.seq, after
        newest = rank
        if not ring.verify(r.key_id, prev.encode() + _canonical(body), stored):
            return r.seq, after
        prev, last = stored, r.seq
    return None, Checkpoint(last, prev, newest)
