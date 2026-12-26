"""Offline field-clinician authority and safe mode (doc section 6, gap #11/#35).

Only a whitelisted set of day-of actions may be queued offline. Booking, reassignment, referral review, order or
eligibility changes, score viewing and authoritative completion are disabled. Queued events keep their original
timestamps and stay pending/unverified until the server validates current assignment and state. Client-wins
conflict resolution is never used: the server's current state is authoritative and conflicts are returned per item.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from .errors import DomainError, ProblemCode

OFFLINE_ALLOWED = frozenset({"check_in", "check_out", "visit_note"})
OFFLINE_DENIED = frozenset(
    {
        "book",
        "reassign",
        "referral_review",
        "change_order",
        "change_eligibility",
        "view_score",
        "complete_visit",
        "cancel",
        "reschedule",
    }
)
MAX_NOTE_CHARS = 280  # narrowly scoped note


def assert_offline_allowed(action: str) -> None:
    if action not in OFFLINE_ALLOWED:
        raise DomainError(
            ProblemCode.OFFLINE_ACTION_NOT_ALLOWED,
            f"'{action}' is not permitted while offline",
            {"allowed": sorted(OFFLINE_ALLOWED)},
        )


@dataclass(frozen=True)
class AuthorizationLease:
    user_id: str
    device_id: str
    issued_at: datetime
    expires_at: datetime
    assignment_version: int

    def valid_at(self, now: datetime) -> bool:
        return self.issued_at <= now < self.expires_at


def issue_lease(user_id: str, device_id: str, now: datetime, assignment_version: int,
                shift_end: datetime, max_lease: timedelta = timedelta(hours=12)) -> AuthorizationLease:
    return AuthorizationLease(user_id, device_id, now, min(shift_end, now + max_lease), assignment_version)


@dataclass(frozen=True)
class QueuedEvent:
    client_event_id: str
    action: str
    appointment_id: str
    occurred_at: datetime  # original device timestamp, preserved
    user_id: str
    device_id: str
    payload: dict = field(default_factory=dict)
    base_assignment_version: int = 0


@dataclass(frozen=True)
class ServerAppointmentView:
    state: str
    assignee: str
    assignment_version: int
    version: int
    open_check_in: bool = False  # the clinician checked in and has not checked out, whatever the state is now

    @property
    def can_check_out(self) -> bool:
        return self.state == "checked_in" or (self.state == "unresolved" and self.open_check_in)


@dataclass(frozen=True)
class SyncItemResult:
    client_event_id: str
    status: str  # accepted | accepted_unverified | conflict | rejected
    code: ProblemCode | None
    detail: str
    occurred_at: datetime
    requires_reauth: bool = False


def sync_queue(
    events: Iterable[QueuedEvent],
    server: dict[str, ServerAppointmentView],
    lease: AuthorizationLease,
    now: datetime,
    revoked_users: frozenset[str] = frozenset(),
    seen_event_ids: frozenset[str] = frozenset(),
    reused_event_ids: frozenset[str] = frozenset(),
) -> list[SyncItemResult]:
    """Validate each queued event server-side. Returns a per-item result; original timestamps are never altered.

    `seen_event_ids` were stored earlier with the same content, so they are accepted again without effect. `reused_event_ids` were stored
    with different content: refusing them is the only way not to lose the new event silently. An id twice in one batch counts once."""
    ordered = sorted(events, key=lambda ev: ev.occurred_at)  # validate in the order things happened on the device
    server = dict(server)  # evolving local copy: an accepted check_in makes a later check_out valid
    results: list[SyncItemResult] = []
    handled: set[str] = set()
    for e in ordered:
        if e.client_event_id in handled:
            continue
        handled.add(e.client_event_id)
        if e.client_event_id in reused_event_ids:
            results.append(SyncItemResult(e.client_event_id, "conflict", ProblemCode.IDEMPOTENCY_KEY_REUSE,
                                          "this event id was already used for a different event", e.occurred_at))
            continue
        if e.client_event_id in seen_event_ids:
            results.append(SyncItemResult(e.client_event_id, "accepted", None, "duplicate replay ignored", e.occurred_at))
            continue
        if e.user_id in revoked_users or e.user_id != lease.user_id or e.device_id != lease.device_id:
            results.append(SyncItemResult(e.client_event_id, "rejected", ProblemCode.AUTHORIZATION_DENIED,
                                          "role revoked or device/user mismatch", e.occurred_at, True))
            continue
        if e.action not in OFFLINE_ALLOWED:
            results.append(SyncItemResult(e.client_event_id, "rejected", ProblemCode.OFFLINE_ACTION_NOT_ALLOWED,
                                          f"'{e.action}' not permitted offline", e.occurred_at))
            continue
        if not (lease.issued_at <= e.occurred_at <= lease.expires_at):
            results.append(SyncItemResult(e.client_event_id, "rejected", ProblemCode.LEASE_EXPIRED,
                                          "event occurred outside the authorization lease", e.occurred_at, True))
            continue
        view = server.get(e.appointment_id)
        if view is None:
            results.append(SyncItemResult(e.client_event_id, "conflict", ProblemCode.NOT_FOUND,
                                          "appointment no longer exists", e.occurred_at))
            continue
        if view.assignee != e.user_id or view.assignment_version != e.base_assignment_version:
            results.append(SyncItemResult(e.client_event_id, "conflict", ProblemCode.VERSION_CONFLICT,
                                          "assignment changed since the day-of schedule was cached", e.occurred_at, True))
            continue
        if view.state.startswith("cancelled") or view.state in ("rescheduled", "no_show"):
            results.append(SyncItemResult(e.client_event_id, "conflict", ProblemCode.ILLEGAL_TRANSITION,
                                          f"appointment is {view.state} on the server", e.occurred_at))
            continue
        if e.action == "check_in" and view.state != "source_confirmed":
            results.append(SyncItemResult(e.client_event_id, "conflict", ProblemCode.ILLEGAL_TRANSITION,
                                          f"cannot check in from {view.state}", e.occurred_at))
            continue
        if e.action == "check_out" and not view.can_check_out:
            results.append(SyncItemResult(e.client_event_id, "conflict", ProblemCode.ILLEGAL_TRANSITION,
                                          f"cannot check out from {view.state}", e.occurred_at))
            continue
        if e.action == "visit_note" and len(str(e.payload.get("text", ""))) > MAX_NOTE_CHARS:
            results.append(SyncItemResult(e.client_event_id, "rejected", ProblemCode.VALIDATION_ERROR,
                                          "note exceeds offline limit", e.occurred_at))
            continue
        if e.action == "visit_note" and not str(e.payload.get("text") or "").strip():
            results.append(SyncItemResult(e.client_event_id, "rejected", ProblemCode.VALIDATION_ERROR,
                                          "note is empty", e.occurred_at))
            continue
        # Valid against current server state; remains an UNVERIFIED clinician-reported fact until the
        # authoritative record (documentation / EVV) is linked.
        results.append(SyncItemResult(e.client_event_id, "accepted_unverified", None,
                                      "validated against current assignment and state", e.occurred_at))
        if e.action == "check_in":
            server[e.appointment_id] = replace(view, state="checked_in", open_check_in=True)
        elif e.action == "check_out":  # an open exception stays open: checking out does not resolve it
            after = "unresolved" if view.state == "unresolved" else "documentation_pending"
            server[e.appointment_id] = replace(view, state=after, open_check_in=False)
    by_id = {r.client_event_id: r for r in results}
    return [by_id[e.client_event_id] for e in events]


@dataclass(frozen=True)
class DeviceState:
    last_verified_at: datetime
    queued_count: int
    lease: AuthorizationLease | None

    def banner(self, now: datetime, stale_after: timedelta = timedelta(minutes=30)) -> dict:
        """Persistent offline/stale banner contents (last verified time and queued-event count)."""
        stale = now - self.last_verified_at > stale_after
        lease_ok = self.lease is not None and self.lease.valid_at(now)
        return {
            "offline": True,
            "stale": stale,
            "last_verified_at": self.last_verified_at.isoformat(),
            "queued_events": self.queued_count,
            "lease_valid": lease_ok,
            "manual_verification_path": stale or not lease_ok,
            "must_reauthenticate": not lease_ok,
        }
