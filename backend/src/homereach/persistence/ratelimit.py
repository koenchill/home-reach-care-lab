"""Shared rate limiter (OPS-4): the budget lives in the database, so it holds across API instances and restarts.

Method: sliding-window counter over one-minute slots. A request is let through if
`hits in this minute + 1 + hits in the previous minute * (share of that minute still inside the window) <= limit`.
That keeps the in-memory limiter's promise (no more than `limit` per user and bucket in any rolling minute, up to rounding) without
a row per request, and without the double burst at a minute boundary that a plain per-minute counter allows.

Rules this module keeps:

* **Atomic.** The count is raised by one conditional `UPDATE` that checks the limit in the same statement, so two instances racing on
  the last slot cannot both get it. Only requests that are let through are counted, as with the in-memory limiter.
* **Its own transaction.** The check commits at once, on a connection of its own, because the request's transaction is rolled back
  when a command fails and a rolled-back request must still have used its budget (the audit of a denial does the same).
* **Its own small connection pool.** Each request already holds a connection when it asks for this one. Taking the second from the same
  pool could leave every connection held by a request waiting for another, so the limiter has a separate pool that nothing waits on.
* **Fail closed.** If the database cannot be reached the error propagates (the API answers 503 as for any storage outage); a limiter
  that quietly lets everything through when it cannot count would be no limiter.
* **Row-level security applies.** The check runs in a tenant session; rows are per tenant.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import Engine, create_engine, delete, literal, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session, sessionmaker

from .db import session_factory, tenant_session
from .models import RateWindow

WINDOW_SECONDS = 60


def retry_after(limit: int, previous: int, current: int, fraction: float, window: int = WINDOW_SECONDS) -> int:
    """Whole seconds until a refused request would be let through, assuming nobody else makes one meanwhile.
    `fraction` is how far into the current slot we are (0 to 1)."""
    if current + 1 <= limit:
        # Refused only because of last minute's weight, which shrinks linearly; wait until it has shrunk enough.
        needed = 1 - (limit - current - 1) / previous if previous else fraction
        wait = (needed - fraction) * window
    else:
        # This minute is already full: wait for it to end, then for it to count for little enough in the next one.
        needed = 1 - (limit - 1) / current if current else 0.0
        wait = (1 - fraction) * window + max(needed, 0.0) * window
    return max(1, math.ceil(wait))


LIMITER_POOL = 5  # connections of its own, plus as many again for bursts; checks are two or three short statements


def database_limiter(engine: Engine, clock: Callable[[], datetime]) -> DatabaseRateLimiter:
    """A limiter on its own connection pool (see the module note). In-memory SQLite is a single shared connection and is used as is,
    which is what tests need; a SQLite file is refused, because its write lock is held by the request for its whole transaction and
    a second connection would wait it out and fail."""
    if engine.dialect.name == "sqlite":
        if engine.url.database not in (None, "", ":memory:"):
            raise RuntimeError("HOMEREACH_RATE_LIMIT_STORE=database needs PostgreSQL (a SQLite file cannot take a second transaction beside a request)")
        return DatabaseRateLimiter(session_factory(engine), clock)
    own = create_engine(engine.url, pool_size=LIMITER_POOL, max_overflow=LIMITER_POOL, pool_pre_ping=True)
    return DatabaseRateLimiter(session_factory(own), clock)


class DatabaseRateLimiter:
    def __init__(self, factory: sessionmaker[Session], clock: Callable[[], datetime], window: int = WINDOW_SECONDS) -> None:
        self._factory = factory
        self._clock = clock
        self._window = window

    def _insert_if_missing(self, session: Session, tenant: str, subject: str, bucket: str, slot: int) -> bool:
        dialect = session.get_bind().dialect.name
        insert = (postgresql if dialect == "postgresql" else sqlite).insert
        stmt = insert(RateWindow).values(tenant_id=tenant, subject=subject, bucket=bucket, slot=slot, hits=0).on_conflict_do_nothing()
        return session.execute(stmt).rowcount == 1

    def check(self, tenant: str, subject: str, bucket: str, limit: int) -> int | None:
        """None if the request may go ahead (and is now counted); otherwise the seconds to wait."""
        now = self._clock().timestamp()
        slot = int(now // self._window)
        fraction = (now - slot * self._window) / self._window
        key = (RateWindow.tenant_id == tenant, RateWindow.subject == subject, RateWindow.bucket == bucket)
        with tenant_session(self._factory, tenant) as s:
            if self._insert_if_missing(s, tenant, subject, bucket, slot):
                # A new minute for this user and bucket: drop what is now too old to matter, so the table stays small.
                s.execute(delete(RateWindow).where(*key, RateWindow.slot < slot - 1))
            previous = s.scalar(select(RateWindow.hits).where(*key, RateWindow.slot == slot - 1)) or 0
            weight = previous * (1 - fraction)
            counted = s.execute(
                update(RateWindow).where(*key, RateWindow.slot == slot, RateWindow.hits + 1 + literal(weight) <= limit)
                .values(hits=RateWindow.hits + 1)).rowcount
            if counted == 1:
                return None
            current = s.scalar(select(RateWindow.hits).where(*key, RateWindow.slot == slot)) or 0
        return retry_after(limit, previous, current, fraction, self._window)
