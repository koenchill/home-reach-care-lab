"""Tamper-evident, append-only audit log (doc section 18, gap #42).

Each record is chained: hash = HMAC(key, prev_hash + canonical(record)). The public interface only appends; ordinary
app/operator roles have no update/delete path. `verify()` detects any alteration, deletion or reordering.
Details are redacted before they are written: no raw clinical text enters the audit store.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from homereach.observability.redaction import redact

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


def _canonical(d: dict[str, Any]) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), default=str).encode()


def build_record(key: bytes, seq: int, prev_hash: str, ts: str, fields: dict[str, Any]) -> AuditRecord:
    """Shared by the in-memory log and the SQL sink so both produce verifiable, identical chains."""
    body = {"seq": seq, "ts": ts, **fields, "details": redact(fields.get("details") or {}), "prev_hash": prev_hash}
    digest = hmac.new(key, prev_hash.encode() + _canonical(body), hashlib.sha256).hexdigest()
    return AuditRecord(**body, hash=digest)


class AuditLog:
    def __init__(self, key: bytes, clock: Any = None) -> None:
        if not key:
            raise ValueError("audit key required")
        self._key = key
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
            digest = hmac.new(self._key, prev.encode() + _canonical(body), hashlib.sha256).hexdigest()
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


def verify_records(records: list[AuditRecord], key: bytes) -> int | None:
    prev = GENESIS
    for i, r in enumerate(records, start=1):
        body = asdict(r)
        stored = body.pop("hash")
        if r.seq != i or r.prev_hash != prev:
            return r.seq
        expected = hmac.new(key, prev.encode() + _canonical(body), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(stored, expected):
            return r.seq
        prev = stored
    return None
