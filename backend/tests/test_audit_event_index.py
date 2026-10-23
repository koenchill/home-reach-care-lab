"""The index that serves the access review's read of grant uses from the audit chain (migration 0011, OPS-10).

SQLite checks that the migration, the model and the query agree. The PostgreSQL behaviour (concurrent build, plan) is measured in
docs/load-testing.md and exercised by CI's PostgreSQL migration run.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select

from homereach.persistence import models as M

BACKEND = Path(__file__).resolve().parents[1]
INDEX = "ix_audit_event_tenant_kind_actor"


def _indexes(engine) -> dict[str, list[str]]:
    return {i["name"]: i["column_names"] for i in inspect(engine).get_indexes("audit_event")}


@pytest.fixture()
def migrated(tmp_path, monkeypatch):
    url = f"sqlite+pysqlite:///{tmp_path / 'm.db'}"
    monkeypatch.setenv("HOMEREACH_DATABASE_URL", url)
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    yield cfg, engine
    engine.dispose()


def test_migration_creates_the_index_the_model_declares(migrated, tmp_path):
    _, engine = migrated
    assert _indexes(engine)[INDEX] == ["tenant", "kind", "actor"]
    fresh = create_engine(f"sqlite+pysqlite:///{tmp_path / 'f.db'}")
    M.Base.metadata.create_all(fresh)
    assert _indexes(fresh) == _indexes(engine)  # a new database and a migrated one have the same indexes
    fresh.dispose()


def test_downgrade_removes_it_and_upgrade_restores_it(migrated):
    cfg, engine = migrated
    command.downgrade(cfg, "0010")
    assert INDEX not in _indexes(engine)
    assert "ix_audit_event_tenant" in _indexes(engine)  # the older index stays
    command.upgrade(cfg, "head")
    assert INDEX in _indexes(engine)


def test_the_grant_uses_query_is_answered_from_the_index(migrated):
    _, engine = migrated
    query = select(M.AuditEventRow).where(
        M.AuditEventRow.tenant == "t", M.AuditEventRow.kind == "emergency_access",
        M.AuditEventRow.actor.in_({"a", "b"})).order_by(M.AuditEventRow.seq)
    sql = str(query.compile(engine, compile_kwargs={"literal_binds": True}))
    with engine.begin() as c:  # one tenant, many kinds and actors, then statistics, as on a real chain
        c.exec_driver_sql(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 3000) "
            "INSERT INTO audit_event (ts, kind, actor, tenant, action, purpose, result, correlation_id, details, prev_hash, hash) "
            "SELECT 'x', CASE WHEN i % 100 = 0 THEN 'emergency_access' ELSE 'access' END, 'u' || (i % 50), 't', 'a', 'p', 'allow', "
            "'c' || i, '{}', '0', '0' FROM n")
        c.exec_driver_sql("ANALYZE")
    with engine.connect() as c:
        plan = " ".join(str(r[3]) for r in c.exec_driver_sql("EXPLAIN QUERY PLAN " + sql))
    assert INDEX in plan, plan


def test_this_is_still_the_query_the_index_is_for():
    """If the access review's read changes shape, this test says the index needs another look."""
    import inspect as pyinspect

    from homereach.persistence import access

    src = pyinspect.getsource(access._uses)
    assert "AuditEventRow.tenant" in src and "AuditEventRow.kind" in src and "AuditEventRow.actor" in src
    assert os.path.exists(BACKEND / "migrations" / "versions" / "0011_audit_event_use_index.py")
