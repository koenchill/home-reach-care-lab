"""Recovery epoch (fencing), stored in the database.

A restore advances the epoch by one. Job claims carry the epoch they were issued under and are refused when it is lower
than the current one (`policy.matrix.principal_from_claim`). Because the value lives in the restored database, every API and
worker instance sees the same number without anyone setting it per instance.

The effective epoch is `max(stored, configured_floor)`: the optional `HOMEREACH_RECOVERY_EPOCH` setting can only raise the
bar (for example as an emergency override); it can never lower what the database says.

`system_state` is deliberately not a tenant table: the epoch is global to the deployment."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from homereach.domain.errors import DomainError, ProblemCode

from .models import SystemState

KEY = "recovery_epoch"


def stored_epoch(session: Session) -> int:
    row = session.get(SystemState, KEY)
    return row.value if row else 0


def effective_epoch(session: Session, configured_floor: int = 0) -> int:
    return max(stored_epoch(session), configured_floor)


def advance_epoch(session: Session, expected: int, actor: str, now: datetime) -> int:
    """Raise the stored epoch by exactly one. `expected` must equal the current stored value (guards against two operators
    advancing at once, or a retried request advancing twice). The row is locked on PostgreSQL."""
    row = session.execute(select(SystemState).where(SystemState.key == KEY).with_for_update()).scalars().first()
    current = row.value if row else 0
    if expected != current:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "recovery epoch changed; refresh and review",
                          {"current_epoch": current})
    if row is None:
        row = SystemState(key=KEY, value=0, updated_at=now, updated_by=actor)
        session.add(row)
    row.value = current + 1
    row.updated_at = now
    row.updated_by = actor
    session.flush()
    return row.value
