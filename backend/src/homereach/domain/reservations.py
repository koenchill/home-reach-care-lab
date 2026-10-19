"""Shared-resource capacity ledger with leases (doc section 7, gap #38).

All required capacity (clinician, interpreter/equipment pool) is reserved all-or-nothing inside a single
critical section. Leases that expire move to `reconciling` and KEEP capacity held; capacity is only freed by
an idempotent release after source reconciliation, so expiry/cancellation can never double-release or strand it.
The persistence layer mirrors this with per-clinician-day row locks.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .errors import DomainError, ProblemCode
from .scheduling import Interval

HOLDING = {"pending", "confirmed", "reconciling"}


@dataclass
class Hold:
    hold_id: str
    resources: tuple[str, ...]
    interval: Interval
    lease_expires_at: datetime
    state: str = "pending"
    external_id: str | None = None
    released_count: int = 0  # for tests: release must take effect exactly once


@dataclass
class CapacityLedger:
    capacities: dict[str, int]
    _holds: dict[str, Hold] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _used(self, resource: str, interval: Interval) -> int:
        return sum(
            1
            for h in self._holds.values()
            if h.state in HOLDING and resource in h.resources and h.interval.overlaps(interval)
        )

    def reserve(
        self, hold_id: str, resources: list[str], interval: Interval, now: datetime, lease: timedelta
    ) -> Hold:
        with self._lock:
            if hold_id in self._holds:  # idempotent replay of the same booking intent
                return self._holds[hold_id]
            for r in resources:
                if r not in self.capacities:
                    raise DomainError(ProblemCode.CAPACITY_UNAVAILABLE, f"unknown resource {r}")
                if self._used(r, interval) >= self.capacities[r]:
                    raise DomainError(
                        ProblemCode.CAPACITY_UNAVAILABLE, "required capacity is not available", {"resource": r}
                    )
            hold = Hold(hold_id, tuple(resources), interval, now + lease)
            self._holds[hold_id] = hold
            return hold

    def confirm(self, hold_id: str, external_id: str) -> Hold:
        with self._lock:
            h = self._get(hold_id)
            if h.state in ("pending", "reconciling"):
                h.state, h.external_id = "confirmed", external_id
            elif h.state != "confirmed":
                raise DomainError(ProblemCode.ILLEGAL_TRANSITION, f"cannot confirm a {h.state} hold")
            return h

    def release(self, hold_id: str) -> Hold:
        """Idempotent: a second release (e.g. expiry then cancellation) has no further effect."""
        with self._lock:
            h = self._get(hold_id)
            if h.state != "released":
                h.state = "released"
                h.released_count += 1
            return h

    def expire_leases(self, now: datetime) -> list[str]:
        """Lease expiry never auto-confirms and never frees capacity: it flags for reconciliation."""
        moved = []
        with self._lock:
            for h in self._holds.values():
                if h.state == "pending" and h.lease_expires_at <= now:
                    h.state = "reconciling"
                    moved.append(h.hold_id)
        return moved

    def reconcile(self, hold_id: str, remote_external_id: str | None) -> Hold:
        if remote_external_id:
            return self.confirm(hold_id, remote_external_id)
        return self.release(hold_id)

    def get(self, hold_id: str) -> Hold:
        with self._lock:
            return self._get(hold_id)

    def _get(self, hold_id: str) -> Hold:
        try:
            return self._holds[hold_id]
        except KeyError:
            raise DomainError(ProblemCode.NOT_FOUND, "unknown hold") from None
