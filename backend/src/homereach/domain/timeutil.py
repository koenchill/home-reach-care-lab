"""Offset-aware time helpers with IANA zones. Tested on both US DST transition days."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .errors import DomainError, ProblemCode


def require_aware(dt: datetime, name: str = "datetime") -> datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise DomainError(ProblemCode.VALIDATION_ERROR, f"{name} must be timezone-aware")
    return dt


def local_to_utc(d: date, t: time, tz: str) -> datetime:
    """Convert a local wall time to UTC. Nonexistent (spring-forward gap) times are rejected;
    ambiguous (fall-back) times resolve to the first occurrence (fold=0)."""
    zone = ZoneInfo(tz)
    local = datetime.combine(d, t, tzinfo=zone)
    roundtrip = local.astimezone(UTC).astimezone(zone)
    if roundtrip.replace(tzinfo=None) != local.replace(tzinfo=None):
        raise DomainError(ProblemCode.VALIDATION_ERROR, f"{d} {t} does not exist in {tz} (DST gap)")
    return local.astimezone(UTC)


def to_local(dt: datetime, tz: str) -> datetime:
    return require_aware(dt).astimezone(ZoneInfo(tz))


def real_duration(start: datetime, end: datetime) -> timedelta:
    """Elapsed real time (UTC arithmetic), correct across DST changes."""
    return end.astimezone(UTC) - start.astimezone(UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)
