"""OPS-4: the shared rate limiter. The budget lives in the database, so instances and restarts share it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool

from homereach.api.settings import Settings
from homereach.persistence import models as M
from homereach.persistence.db import create_all, session_factory
from homereach.persistence.ratelimit import DatabaseRateLimiter, database_limiter, retry_after

from .apihelp import Env
from .test_ops_config import prod

T0 = datetime(2026, 10, 19, 14, 0, 0, tzinfo=UTC)  # exactly on a minute boundary


class Clock:
    def __init__(self, at: datetime = T0) -> None:
        self.now = at

    def __call__(self) -> datetime:
        return self.now

    def at(self, seconds: float) -> None:
        self.now = T0 + timedelta(seconds=seconds)


@pytest.fixture
def engine():
    e = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    create_all(e)
    return e


def limiter(engine, clock: Clock) -> DatabaseRateLimiter:
    return DatabaseRateLimiter(session_factory(engine), clock)


def use(lim: DatabaseRateLimiter, n: int, limit: int, who: str = "u1", bucket: str = "commands", tenant: str = "t1") -> list[int | None]:
    return [lim.check(tenant, who, bucket, limit) for _ in range(n)]


def hits(engine, who: str = "u1", bucket: str = "commands", tenant: str = "t1") -> int:
    with session_factory(engine)() as s:
        return s.scalar(select(func.coalesce(func.sum(M.RateWindow.hits), 0)).where(
            M.RateWindow.tenant_id == tenant, M.RateWindow.subject == who, M.RateWindow.bucket == bucket))


def test_lets_requests_through_up_to_the_limit_then_refuses_with_a_wait(engine):
    clock = Clock()
    clock.at(10)
    lim = limiter(engine, clock)
    results = use(lim, 6, limit=5)
    assert results[:5] == [None] * 5
    assert isinstance(results[5], int) and results[5] >= 1


def test_a_refused_request_does_not_use_budget(engine):
    clock = Clock()
    lim = limiter(engine, clock)
    use(lim, 8, limit=5)
    assert hits(engine) == 5


@pytest.mark.parametrize("limit", [1, 2, 5, 30])
@pytest.mark.parametrize("start", [0.0, 10.5, 30.0, 59.5])
@pytest.mark.parametrize("gap", [0.0, 60.0, 75.0])  # 0: all in one minute; others: the next attempts fall in the following minute
def test_the_advertised_wait_is_honest(engine, limit, start, gap):
    """Wait as long as told and the request goes through; two seconds less and it is still refused (not told to wait needlessly long,
    allowing a second for rounding up)."""
    clock = Clock()
    clock.at(start)
    lim = limiter(engine, clock)
    use(lim, limit, limit)
    clock.at(start + gap)
    wait = None
    for _ in range(limit + 2):
        wait = lim.check("t1", "u1", "commands", limit)
        if wait is not None:
            break
    assert wait is not None
    refused_at = clock.now
    if wait > 2:
        clock.now = refused_at + timedelta(seconds=wait - 2)
        assert lim.check("t1", "u1", "commands", limit) is not None
    clock.now = refused_at + timedelta(seconds=wait)
    assert lim.check("t1", "u1", "commands", limit) is None


def test_no_double_burst_at_a_minute_boundary(engine):
    clock = Clock()
    clock.at(59.5)
    lim = limiter(engine, clock)
    assert use(lim, 30, limit=30) == [None] * 30
    clock.at(60.5)  # a new calendar minute, but only a second after the burst
    assert lim.check("t1", "u1", "commands", 30) is not None
    clock.at(119.5)  # a full minute after the burst: nearly all of the budget is back
    back = [r for r in use(lim, 30, limit=30) if r is None]
    assert 27 <= len(back) <= 30


def test_two_instances_share_one_budget(engine):
    clock = Clock()
    a, b = limiter(engine, clock), limiter(engine, clock)  # two API instances over one database
    assert use(a, 20, limit=30) == [None] * 20
    assert use(b, 10, limit=30) == [None] * 10
    assert a.check("t1", "u1", "commands", 30) is not None
    assert b.check("t1", "u1", "commands", 30) is not None


def test_the_budget_survives_a_restart(engine):
    clock = Clock()
    use(limiter(engine, clock), 30, limit=30)
    restarted = limiter(engine, clock)  # a fresh process: nothing in memory
    assert restarted.check("t1", "u1", "commands", 30) is not None


def test_budgets_are_per_user_per_bucket_and_per_tenant(engine):
    lim = limiter(engine, Clock())
    use(lim, 3, limit=3)
    assert lim.check("t1", "u1", "commands", 3) is not None
    assert lim.check("t1", "u2", "commands", 3) is None
    assert lim.check("t1", "u1", "predictions", 3) is None
    assert lim.check("t2", "u1", "commands", 3) is None


def test_old_counts_are_removed_as_new_minutes_start(engine):
    clock = Clock()
    lim = limiter(engine, clock)
    for minute in range(6):
        clock.at(minute * 60 + 1)
        use(lim, 2, limit=30)
    with session_factory(engine)() as s:
        assert s.scalar(select(func.count()).select_from(M.RateWindow)) <= 2


def test_retry_after_arithmetic():
    assert retry_after(30, 0, 30, 0.5) == 32  # the rest of this minute (30s), then 2s for it to count for little enough
    assert retry_after(1, 0, 1, 0.0) == 120  # one request a minute: a full minute and then the next one's weight
    assert retry_after(30, 30, 0, 0.0) == 2  # refused only by last minute's weight: it falls by 1/30 in two seconds
    assert retry_after(30, 10, 29, 0.999) >= 1


# ---- through the API ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("store", ["memory", "database"])
def test_api_limit_returns_429_with_retry_after_and_failed_commands_use_budget(store):
    mono = {"t": 0.0}
    e = Env(mono=lambda: mono["t"], rate_limit_store=store)
    e.init()
    slot = e.first_slot("S-101", "C-1")
    codes = [e.book("S-105", slot, version=1).status_code for _ in range(31)]  # each is refused (409) and rolled back, yet counted
    assert codes[:30] == [409] * 30 and codes[30] == 429
    r = e.book("S-105", slot, version=1)
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1 and r.json()["error"]["code"] == "rate_limited"
    wait = int(r.headers["retry-after"])
    mono["t"] = 61.0
    e.now += timedelta(seconds=wait)  # the database limiter counts in the application clock
    assert e.book("S-105", slot, version=1).status_code == 409


def test_two_api_instances_over_one_database_share_a_budget():
    a = Env(rate_limit_store="database")
    a.init()
    b = Env(rate_limit_store="database")
    b.app.state.session_factory = a.app.state.session_factory  # the second instance reads the same database
    b.app.state.limiter = DatabaseRateLimiter(a.app.state.session_factory, lambda: b.now)
    slot = a.first_slot("S-101", "C-1")
    first = [a.book("S-105", slot, version=1).status_code for _ in range(20)]
    second = [b.book("S-105", slot, version=1).status_code for _ in range(11)]
    assert first == [409] * 20 and second[:10] == [409] * 10 and second[10] == 429


def test_when_the_limiter_cannot_count_the_request_fails_closed():
    e = Env(rate_limit_store="database")
    e.init()
    slot = e.first_slot("S-101", "C-1")

    def down(*_a, **_k):
        raise OperationalError("select", {}, Exception("connection refused"))

    e.app.state.limiter.check = down
    r = e.book("S-105", slot, version=1)
    assert r.status_code == 503 and "connection refused" not in r.text


# ---- settings -----------------------------------------------------------------------------------------------------------
def test_store_defaults_follow_the_database():
    assert Settings(database_url="sqlite+pysqlite://").effective_rate_limit_store == "memory"
    assert Settings(database_url="postgresql+psycopg://x@db/h").effective_rate_limit_store == "database"
    assert Settings(database_url="postgresql+psycopg://x@db/h", rate_limit_store="memory").effective_rate_limit_store == "memory"


def test_production_requires_the_shared_store_and_an_unknown_value_is_refused():
    prod().validate_for_production()
    prod(rate_limit_store="database").validate_for_production()
    with pytest.raises(RuntimeError, match="HOMEREACH_RATE_LIMIT_STORE=database"):
        prod(rate_limit_store="memory").validate_for_production()
    with pytest.raises(RuntimeError, match="HOMEREACH_RATE_LIMIT_STORE must be one of"):
        Settings(rate_limit_store="redis").validate_for_production()


def test_the_shared_store_is_refused_on_a_sqlite_file():
    with pytest.raises(RuntimeError, match="needs PostgreSQL"):
        database_limiter(create_engine("sqlite+pysqlite:///./does-not-matter.sqlite"), Clock())
