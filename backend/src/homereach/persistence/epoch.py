"""Recovery epoch (fencing), stored in the database.

A restore advances the epoch by one. Job claims carry the epoch they were issued under and are refused when it is lower
than the current one (`policy.matrix.principal_from_claim`). Because the value lives in the restored database, every API and
worker instance sees the same number without anyone setting it per instance.

The effective epoch is `max(stored, configured_floor)`: the optional `HOMEREACH_RECOVERY_EPOCH` setting can only raise the
bar (for example as an emergency override); it can never lower what the database says.

`system_state` is deliberately not a tenant table: the epoch is global to the deployment."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from homereach.domain.errors import DomainError, ProblemCode

from .models import SystemState

KEY = "recovery_epoch"


def read_high_water(path: str) -> int:
    """The highest epoch recorded outside the database. A missing file is 0. A file that is not a whole number is refused,
    so a damaged record is not treated as 'nothing seen yet'."""
    if not path:
        return 0
    file = Path(path)
    if not file.exists():
        return 0
    text = file.read_text(encoding="utf-8").strip()
    if not text:
        return 0
    if not text.isdigit():
        raise ValueError("recovery epoch high-water file is not a whole number")
    return int(text)


def write_high_water(path: str, value: int) -> int:
    """Raise the file to `value` if that is higher. Never lowers it, so restoring an older database does not erase it.
    Returns the value in the file afterwards. An empty path does nothing."""
    if not path:
        return 0
    current = read_high_water(path)
    if value <= current:
        return current
    file = Path(path)
    temporary = file.with_name(file.name + ".tmp")
    temporary.write_text(f"{value}\n", encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, file)
    return value


def stored_epoch(session: Session) -> int:
    row = session.get(SystemState, KEY)
    return row.value if row else 0


def effective_epoch(session: Session, configured_floor: int = 0) -> int:
    return max(stored_epoch(session), configured_floor)


@dataclass(frozen=True)
class EpochStatus:
    stored: int
    floor: int  # HOMEREACH_RECOVERY_EPOCH
    seen: int  # the highest stored value this process has read before this reading
    behind: bool  # the database holds a lower epoch than the deployment has used: a restore that has not been fenced yet

    @property
    def highest_known(self) -> int:
        return max(self.stored, self.floor, self.seen)


def check(state: Any, stored: int) -> EpochStatus:
    """Compare what the database says with what this deployment already knows: the configured floor, the highest value this
    process has read, and the high-water file (`HOMEREACH_EPOCH_SEEN_FILE`), which is outside the database so a restore does
    not rewind it. A database that has gone *down* was restored from an older backup and has not been fenced yet. `state` is
    `app.state`. The in-memory mark and the file only rise."""
    floor = state.settings.recovery_epoch
    path = getattr(state.settings, "epoch_seen_file", "") or ""
    file_seen = read_high_water(path)
    memory = getattr(state, "epoch_seen", 0)
    seen = max(memory, file_seen)
    state.epoch_seen = max(seen, stored)
    write_high_water(path, state.epoch_seen)
    return EpochStatus(stored=stored, floor=floor, seen=seen, behind=stored < max(floor, seen))


def advance_epoch(session: Session, expected: int, actor: str, now: datetime, known: int = 0) -> int:
    """Raise the stored epoch to one above the highest epoch ever known: the stored value, the configured floor or anything this
    process has seen (`known`). Without a floor that is exactly one step. After a restore the stored value can be lower than claims
    already issued; stepping one from there would leave the effective epoch where it was and fence nothing.
    `expected` must equal the current stored value (guards against two operators advancing at once, or a retried request advancing
    twice). The row is locked on PostgreSQL."""
    row = session.execute(select(SystemState).where(SystemState.key == KEY).with_for_update()).scalars().first()
    current = row.value if row else 0
    if expected != current:
        raise DomainError(ProblemCode.VERSION_CONFLICT, "recovery epoch changed; refresh and review",
                          {"current_epoch": current})
    if row is None:
        row = SystemState(key=KEY, value=0, updated_at=now, updated_by=actor)
        session.add(row)
    row.value = max(current, known) + 1
    row.updated_at = now
    row.updated_by = actor
    session.flush()
    return row.value
