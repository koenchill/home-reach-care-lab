"""Correlation/causation IDs propagated across request -> outbox -> job -> source call -> reconciliation (doc gap #42)."""

from __future__ import annotations

import uuid
from contextvars import ContextVar
from dataclasses import dataclass

_current: ContextVar[Trace | None] = ContextVar("homereach_trace", default=None)


@dataclass(frozen=True)
class Trace:
    correlation_id: str
    causation_id: str | None = None
    span_id: str = ""

    def child(self) -> Trace:
        """New span whose cause is this span; correlation stays constant for the whole business flow."""
        sid = uuid.uuid4().hex[:16]
        return Trace(self.correlation_id, self.span_id or self.correlation_id, sid)


def start_trace(correlation_id: str | None = None) -> Trace:
    t = Trace(correlation_id or uuid.uuid4().hex, None, uuid.uuid4().hex[:16])
    _current.set(t)
    return t


def current_trace() -> Trace:
    t = _current.get()
    return t if t is not None else start_trace()


def set_trace(t: Trace) -> None:
    _current.set(t)


def to_headers(t: Trace) -> dict[str, str]:
    return {"x-correlation-id": t.correlation_id, "x-causation-id": t.span_id}


def from_envelope(correlation_id: str, causation_id: str | None) -> Trace:
    """Rebuild a trace inside a worker from the outbox envelope."""
    t = Trace(correlation_id, causation_id, uuid.uuid4().hex[:16])
    _current.set(t)
    return t
