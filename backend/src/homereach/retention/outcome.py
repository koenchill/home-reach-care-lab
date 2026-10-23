"""Whether the latest retention run for a tenant finished or failed, kept after the process has exited (OPS-6).

One integer in `system_state` per tenant. The key is a hash of the tenant id, so the table stays a list of integers and a tenant id
is not a metric label; `updated_by` holds the tenant id for a person reading the row. The value is 1 when the latest run finished
and 0 when it was refused or failed. A tenant that has never run has no row: that is neither a failure nor a success, because
nothing schedules the job until there is hosting.

The row is only as trustworthy as the database. A run that cannot open the database leaves no row, and the process exit status is
the signal for that case.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from homereach.persistence.models import SystemState

PREFIX = "retention_ok."  # plus 40 hex characters: 53, inside the 64-character key
log = logging.getLogger("homereach.retention")


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def key_for(tenant: str) -> str:
    return PREFIX + hashlib.sha256(tenant.encode()).hexdigest()[:40]


def record(session: Session, tenant: str, *, ok: bool, now: datetime) -> None:
    """Store the outcome. Does not commit."""
    row = session.get(SystemState, key_for(tenant))
    value, when, who = (1 if ok else 0), _aware(now), tenant[:64]
    if row is None:
        session.add(SystemState(key=key_for(tenant), value=value, updated_at=when, updated_by=who))
    else:
        row.value, row.updated_at, row.updated_by = value, when, who


def failed_tenants(session: Session) -> int:
    """How many tenants have a latest run that failed. Never-run tenants are not counted."""
    return session.execute(select(func.count()).select_from(SystemState).where(
        SystemState.key.startswith(PREFIX), SystemState.value == 0)).scalar_one()


def remember(factory: sessionmaker[Session] | Callable[[], Session], tenant: str, *, ok: bool, now: datetime) -> bool:
    """Store the outcome and commit. False when it could not be stored; the caller still reports the run's own result."""
    try:
        with factory() as session:
            record(session, tenant, ok=ok, now=now)
            session.commit()
        return True
    except Exception as exc:
        log.error("retention outcome was not stored (%s)", type(exc).__name__)
        return False
