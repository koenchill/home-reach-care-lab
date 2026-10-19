"""Deterministic feasible-slot enumeration (doc section 7).

Hard constraints are evaluated before any optimisation: skill/credential scope and currency, authorised
geography, language or approved interpreter, patient availability, equipment, sufficient duration, clinician
shift, breaks, travel to/from adjacent appointments (versioned routing source) and no conflicting reservation.
Infeasible plans are *explained*; constraints are never silently relaxed and difficult patients never dropped.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Protocol

from .timeutil import require_aware

# ---- reasons (stable strings surfaced as `blocked_reasons`) --------------------------------------
SKILL = "service_skill_not_in_scope"
CREDENTIAL_EXPIRED = "credential_expired"
LICENSE_STATE = "license_state_mismatch"
GEOGRAPHY = "outside_service_area"
LANGUAGE = "language_or_interpreter_unavailable"
EQUIPMENT = "equipment_unavailable"
WINDOW = "outside_patient_window"
SHIFT = "outside_clinician_shift"
BREAK = "overlaps_break"
TRAVEL = "insufficient_travel_time"
CONFLICT = "conflicting_reservation"
NO_CLINICIANS = "no_clinicians_supplied"


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        require_aware(self.start, "start")
        require_aware(self.end, "end")
        if self.end <= self.start:
            raise ValueError("interval end must be after start")

    def overlaps(self, other: Interval) -> bool:
        return self.start < other.end and other.start < self.end


@dataclass(frozen=True)
class Credential:
    license_state: str
    license_ref: str  # opaque reference to primary-source verification; never a raw license number in logs
    expires_on: date
    verified_on: date
    scope: frozenset[str]


@dataclass(frozen=True)
class Busy:
    interval: Interval
    location: str


@dataclass
class Clinician:
    id: str
    credential: Credential
    languages: frozenset[str]
    service_areas: frozenset[str]
    shifts: Sequence[Interval]
    breaks: Sequence[Interval] = ()
    busy: Sequence[Busy] = ()
    home_base: str = "depot"


@dataclass(frozen=True)
class VisitRequest:
    referral_id: str
    service: str
    duration: timedelta
    patient_region: str
    patient_location: str
    patient_state: str
    language: str
    interpreter_ok: bool
    windows: Sequence[Interval]
    equipment: frozenset[str] = frozenset()


@dataclass
class ResourcePool:
    """Interpreter/equipment pools with explicit capacity (doc gap #38)."""

    id: str
    capacity: int
    bookings: list[Interval] = field(default_factory=list)

    def free(self, window: Interval) -> bool:
        return sum(1 for b in self.bookings if b.overlaps(window)) < self.capacity


class TravelTimes(Protocol):
    version: str
    degraded: bool

    def minutes(self, origin: str, destination: str) -> int: ...


class FixedBufferTravel:
    """Fallback when the routing service is down (degraded mode, flagged in the response)."""

    version = "fixed-buffer-v1"
    degraded = True

    def __init__(self, minutes: int = 20) -> None:
        self._m = minutes

    def minutes(self, origin: str, destination: str) -> int:
        return 0 if origin == destination else self._m


@dataclass(frozen=True)
class Slot:
    clinician_id: str
    interval: Interval
    interpreter_pool: str | None
    travel_version: str
    degraded_travel: bool


@dataclass(frozen=True)
class SlotResult:
    slots: tuple[Slot, ...]
    blocked: dict[str, int]  # reason -> number of (clinician, candidate) rejections
    explanation: tuple[str, ...]


def _credential_reason(c: Clinician, req: VisitRequest, day: date) -> str | None:
    if req.service not in c.credential.scope:
        return SKILL
    if c.credential.expires_on < day:
        return CREDENTIAL_EXPIRED
    if c.credential.license_state != req.patient_state:
        return LICENSE_STATE
    return None


def enumerate_slots(
    request: VisitRequest,
    clinicians: Iterable[Clinician],
    travel: TravelTimes,
    interpreters: ResourcePool | None = None,
    equipment: dict[str, ResourcePool] | None = None,
    step: timedelta = timedelta(minutes=15),
) -> SlotResult:
    clinicians = list(clinicians)
    blocked: Counter[str] = Counter()
    slots: list[Slot] = []
    if not clinicians:
        return SlotResult((), {NO_CLINICIANS: 1}, ("No clinicians were supplied for this request.",))

    equipment = equipment or {}
    for c in clinicians:
        for window in request.windows:
            for shift in c.shifts:
                lo, hi = max(window.start, shift.start), min(window.end, shift.end)
                if lo >= hi:
                    blocked[WINDOW if window.end <= shift.start or window.start >= shift.end else SHIFT] += 1
                    continue
                cur = lo
                while cur + request.duration <= hi:
                    cand = Interval(cur, cur + request.duration)
                    reason = _check(c, request, cand, travel, interpreters, equipment)
                    if reason is None:
                        pool_id = None
                        if request.language not in c.languages and interpreters is not None:
                            pool_id = interpreters.id
                        slots.append(Slot(c.id, cand, pool_id, travel.version, travel.degraded))
                    else:
                        blocked[reason] += 1
                    cur += step
                if cur == lo:  # shift/window shorter than the visit
                    blocked[SHIFT] += 1

    slots.sort(key=lambda s: (s.interval.start, s.clinician_id))
    explanation = tuple(f"{n} candidate(s) rejected: {r}" for r, n in sorted(blocked.items()))
    if not slots and not explanation:
        explanation = ("No feasible slot; no candidates inside patient windows and shifts.",)
    return SlotResult(tuple(slots), dict(blocked), explanation)


def _check(
    c: Clinician,
    req: VisitRequest,
    cand: Interval,
    travel: TravelTimes,
    interpreters: ResourcePool | None,
    equipment: dict[str, ResourcePool],
) -> str | None:
    if (r := _credential_reason(c, req, cand.start.date())) is not None:
        return r
    if req.patient_region not in c.service_areas:
        return GEOGRAPHY
    if req.language not in c.languages:
        if not (req.interpreter_ok and interpreters is not None and interpreters.free(cand)):
            return LANGUAGE
    for item in req.equipment:
        pool = equipment.get(item)
        if pool is None or not pool.free(cand):
            return EQUIPMENT
    if any(b.overlaps(cand) for b in c.breaks):
        return BREAK
    if any(b.interval.overlaps(cand) for b in c.busy):
        return CONFLICT
    # travel to and from adjacent appointments
    prev = max((b for b in c.busy if b.interval.end <= cand.start), key=lambda b: b.interval.end, default=None)
    nxt = min((b for b in c.busy if b.interval.start >= cand.end), key=lambda b: b.interval.start, default=None)
    if prev is not None:
        need = timedelta(minutes=travel.minutes(prev.location, req.patient_location))
        if prev.interval.end + need > cand.start:
            return TRAVEL
    if nxt is not None:
        need = timedelta(minutes=travel.minutes(req.patient_location, nxt.location))
        if cand.end + need > nxt.interval.start:
            return TRAVEL
    return None


def is_slot_still_feasible(
    slot: Slot,
    request: VisitRequest,
    clinician: Clinician,
    travel: TravelTimes,
    interpreters: ResourcePool | None = None,
    equipment: dict[str, ResourcePool] | None = None,
) -> str | None:
    """Re-check a single slot under the booking transaction. Returns a blocking reason or None."""
    return _check(clinician, request, slot.interval, travel, interpreters, equipment or {})
