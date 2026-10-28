"""Correlation/causation IDs propagated across request -> outbox -> job -> source call -> reconciliation (doc gap #42)."""

from __future__ import annotations

import re
import uuid
from contextvars import ContextVar
from dataclasses import dataclass

_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")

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


def parse_traceparent(value: str) -> tuple[str, str] | None:
    """W3C `traceparent`, version 00. Returns `(trace_id, span_id)`, or None when the header is not that form.
    An all-zero id is rejected. This does not send the span anywhere; a collector is still H2.1."""
    match = _TRACEPARENT.fullmatch(value.strip().lower())
    if match is None:
        return None
    trace_id, span_id, _flags = match.groups()
    if trace_id == "0" * 32 or span_id == "0" * 16:
        return None
    return trace_id, span_id


def from_envelope(correlation_id: str, causation_id: str | None) -> Trace:
    """Rebuild a trace inside a worker from the outbox envelope."""
    t = Trace(correlation_id, causation_id, uuid.uuid4().hex[:16])
    _current.set(t)
    return t
