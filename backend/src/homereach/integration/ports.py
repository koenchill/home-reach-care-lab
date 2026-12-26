"""Ports to systems the platform does not own. Real connectors implement these behind a partner agreement; this repository
ships only fakes. The platform never assumes a DB transaction controls a remote system: writebacks are asynchronous, keyed by an
idempotency key, and an unknown outcome is reconciled rather than guessed."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class RawSourceEvent:
    cursor: str
    body: dict[str, Any]


@dataclass(frozen=True)
class SourceBatch:
    events: list[RawSourceEvent]
    next_cursor: str


class SourceAdapter(Protocol):
    """Read-only, per-partner, scoped adapter. `fetch` returns events strictly after `cursor`."""

    source_system: str

    def fetch(self, cursor: str, limit: int) -> SourceBatch: ...


@dataclass(frozen=True)
class WritebackResult:
    status: str  # confirmed | rejected | unavailable (transient; outcome unknown)
    external_id: str | None = None
    source_version: int | None = None
    reason: str = ""


@dataclass(frozen=True)
class LookupResult:
    status: str  # found | absent | unknown
    external_id: str | None = None
    source_version: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CancelResult:
    status: str  # cancelled | absent (the source has no such booking) | rejected | unavailable (transient; outcome unknown)
    reason: str = ""


class SchedulerPort(Protocol):
    def writeback(self, idempotency_key: str, appointment: dict[str, Any]) -> WritebackResult: ...

    def cancel(self, idempotency_key: str, booking: dict[str, Any]) -> CancelResult:
        """Cancel the booking made under `booking["booking_key"]`. The same idempotency key returns the same outcome. After
        `cancelled` or `absent`, a connector must not let a late writeback with that booking key create the booking."""
        ...

    def lookup(self, idempotency_key: str) -> LookupResult: ...


class NoticePort(Protocol):
    """Deliver one notice. The same idempotency key returns the same outcome. Delivery is not acknowledgement."""

    def deliver(self, idempotency_key: str, notice: dict[str, Any]) -> str: ...
