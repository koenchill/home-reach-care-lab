"""Deterministic fakes for tests and the local demo. They carry no real data and make no network calls."""

from __future__ import annotations

from typing import Any

from .ports import CancelResult, LookupResult, RawSourceEvent, SourceBatch, WritebackResult


class FakeSource:
    def __init__(self, source_system: str = "synthetic-ehr") -> None:
        self.source_system = source_system
        self._events: list[RawSourceEvent] = []
        self.fetch_calls: list[str] = []

    def publish(self, body: dict[str, Any]) -> str:
        cursor = f"{len(self._events) + 1:08d}"
        self._events.append(RawSourceEvent(cursor, body))
        return cursor

    def fetch(self, cursor: str, limit: int) -> SourceBatch:
        self.fetch_calls.append(cursor)
        after = [e for e in self._events if e.cursor > cursor][:limit]
        return SourceBatch(after, after[-1].cursor if after else cursor)


class FakeScheduler:
    """Scripted outcomes per call. `outcomes` is consumed in order; the default is `confirmed`."""

    def __init__(self) -> None:
        self.outcomes: list[str] = []
        self.remote: dict[str, WritebackResult] = {}
        self.calls: list[str] = []
        self.cancel_outcomes: list[str] = []  # consumed in order; the default cancels what the remote holds
        self.cancel_calls: list[str] = []
        self.lookup_mode: str | None = None  # override: found | absent | unknown

    def script(self, *outcomes: str) -> None:
        self.outcomes.extend(outcomes)

    def writeback(self, idempotency_key: str, appointment: dict[str, Any]) -> WritebackResult:
        self.calls.append(idempotency_key)
        if idempotency_key in self.remote:  # idempotent: the same key never creates a second booking
            return self.remote[idempotency_key]
        outcome = self.outcomes.pop(0) if self.outcomes else "confirmed"
        if outcome == "confirmed":
            res = WritebackResult("confirmed", f"EXT-{len(self.remote) + 1:04d}", 1)
            self.remote[idempotency_key] = res
            return res
        if outcome == "timeout_but_applied":  # the remote booked it but the response was lost
            self.remote[idempotency_key] = WritebackResult("confirmed", f"EXT-{len(self.remote) + 1:04d}", 1)
            return WritebackResult("unavailable", reason="timeout")
        if outcome == "rejected":
            return WritebackResult("rejected", reason="slot no longer available at source")
        return WritebackResult("unavailable", reason="source unavailable")

    def cancel(self, idempotency_key: str, booking: dict[str, Any]) -> CancelResult:
        self.cancel_calls.append(idempotency_key)
        outcome = self.cancel_outcomes.pop(0) if self.cancel_outcomes else "ok"
        if outcome == "rejected":
            return CancelResult("rejected", "the source does not allow this cancellation")
        if outcome == "unavailable":
            return CancelResult("unavailable", "source unavailable")
        held = self.remote.pop(booking["booking_key"], None)
        if outcome == "timeout_but_applied":  # the remote cancelled it but the response was lost
            return CancelResult("unavailable", "timeout")
        return CancelResult("absent" if held is None else "cancelled")

    def lookup(self, idempotency_key: str) -> LookupResult:
        if self.lookup_mode == "unknown":
            return LookupResult("unknown")
        res = self.remote.get(idempotency_key)
        if self.lookup_mode == "absent" or res is None:
            return LookupResult("absent") if self.lookup_mode != "unknown" else LookupResult("unknown")
        return LookupResult("found", res.external_id, res.source_version)


class FakeNotifier:
    """Scripted delivery outcomes. The same idempotency key is not sent twice. The default outcome is `delivered`."""

    def __init__(self) -> None:
        self.outcomes: list[str] = []
        self.sent: dict[str, str] = {}

    def script(self, *outcomes: str) -> None:
        self.outcomes.extend(outcomes)

    def deliver(self, idempotency_key: str, notice: dict[str, Any]) -> str:
        if idempotency_key in self.sent:
            return self.sent[idempotency_key]
        status = self.outcomes.pop(0) if self.outcomes else "delivered"
        self.sent[idempotency_key] = status
        return status
