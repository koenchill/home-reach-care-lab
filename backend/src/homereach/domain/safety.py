"""Clinician safety check-in and lone-worker response (doc section 7, gap #10/#39).

A missed check-out after planned duration + grace alerts the on-call supervisor. The alert has primary/backup
coverage, acknowledgement and escalation timers, a welfare-check route and an immutable disposition. A locally
queued (offline) check-out is UNVERIFIED until the server validates it and never suppresses a server-side alert.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .errors import DomainError, ProblemCode


@dataclass(frozen=True)
class CheckEvent:
    appointment_id: str
    kind: str  # check_in | check_out
    occurred_at: datetime
    server_verified: bool
    source: str = "online"  # online | offline_queue


@dataclass(frozen=True)
class EscalationPolicy:
    grace: timedelta = timedelta(minutes=15)
    primary_ack: timedelta = timedelta(minutes=10)
    backup_ack: timedelta = timedelta(minutes=10)


MINIMUM_RESPONDER_DATA = ("appointment_id", "clinician_id", "last_known_location_ref", "planned_end")


@dataclass
class SafetyAlert:
    appointment_id: str
    clinician_id: str
    raised_at: datetime
    primary: str
    backup: str
    welfare_check_route: str
    acknowledged_by: str | None = None
    acknowledged_at: datetime | None = None
    disposition: str | None = None
    disposition_by: str | None = None
    closed_at: datetime | None = None
    log: list[str] = field(default_factory=list)

    def level(self, now: datetime, policy: EscalationPolicy = EscalationPolicy()) -> str:
        if self.closed_at is not None:
            return "closed"
        if self.acknowledged_at is not None:
            return "acknowledged"
        elapsed = now - self.raised_at
        if elapsed < policy.primary_ack:
            return "primary"
        if elapsed < policy.primary_ack + policy.backup_ack:
            return "backup"
        return "welfare_check"

    def acknowledge(self, by: str, at: datetime) -> None:
        if self.closed_at is not None:
            raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "alert already closed")
        self.acknowledged_by, self.acknowledged_at = by, at
        self.log.append(f"{at.isoformat()} acknowledged by {by}")

    def close(self, disposition: str, by: str, at: datetime) -> None:
        """Disposition is immutable once recorded."""
        if self.disposition is not None:
            raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "disposition is immutable")
        if not disposition.strip():
            raise DomainError(ProblemCode.MISSING_EVIDENCE, "a disposition is required")
        self.disposition, self.disposition_by, self.closed_at = disposition, by, at
        self.log.append(f"{at.isoformat()} closed by {by}: {disposition}")


def drill_recorded() -> bool:
    """The downtime and lone-worker drills are H4.1. This service does not record that either was run."""
    return False


def check_missed_checkout(
    appointment_id: str,
    clinician_id: str,
    planned_end: datetime,
    events: list[CheckEvent],
    now: datetime,
    primary: str,
    backup: str,
    welfare_route: str = "welfare_check_protocol_v1",
    policy: EscalationPolicy = EscalationPolicy(),
) -> SafetyAlert | None:
    """Return an alert if no SERVER-VERIFIED check-out exists past planned end + grace."""
    if not any(e.kind == "check_in" for e in events):
        return None  # never started; handled by no-show/late-arrival workflow, not lone-worker alert
    verified_out = [e for e in events if e.kind == "check_out" and e.server_verified]
    if verified_out:
        return None
    if now < planned_end + policy.grace:
        return None
    return SafetyAlert(
        appointment_id=appointment_id,
        clinician_id=clinician_id,
        raised_at=planned_end + policy.grace,
        primary=primary,
        backup=backup,
        welfare_check_route=welfare_route,
    )
