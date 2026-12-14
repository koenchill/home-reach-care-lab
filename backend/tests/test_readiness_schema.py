"""OPS-2 and OPS-3: schema-at-head check, startup refusal, and the liveness/readiness split."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from homereach.api.app import create_app
from homereach.api.settings import Settings
from homereach.persistence import schema_version as sv

from .apihelp import Env
from .keyfiles import EPOCH_SEEN_FILE, shared_key_dir

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def memory_engine():
    return create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})


def stamp(engine, revision: str | None) -> None:
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"))
        c.execute(text("DELETE FROM alembic_version"))
        if revision:
            c.execute(text("INSERT INTO alembic_version VALUES (:r)"), {"r": revision})


def revisions() -> tuple[str, str]:
    scripts = ScriptDirectory(str(MIGRATIONS))
    head = scripts.get_current_head()
    older = scripts.get_revision(head).down_revision
    assert isinstance(older, str)
    return head, older


# ---- schema status ------------------------------------------------------------------------------------------------
def test_status_ok_when_database_is_at_head():
    head, _ = revisions()
    e = memory_engine()
    stamp(e, head)
    s = sv.schema_status(e, MIGRATIONS)
    assert (s.state, s.current, s.head, s.ok) == ("ok", head, head, True)


def test_status_behind_when_a_migration_has_not_run():
    head, older = revisions()
    e = memory_engine()
    stamp(e, older)
    s = sv.schema_status(e, MIGRATIONS)
    assert (s.state, s.current, s.head, s.ok) == ("behind", older, head, False)


def test_status_ahead_when_database_was_migrated_by_newer_code():
    e = memory_engine()
    stamp(e, "9999_from_the_future")
    assert sv.schema_status(e, MIGRATIONS).state == "ahead"


def test_status_not_migrated_when_there_is_no_history():
    assert sv.schema_status(memory_engine(), MIGRATIONS).state == "not_migrated"
    e = memory_engine()
    stamp(e, None)
    assert sv.schema_status(e, MIGRATIONS).state == "not_migrated"


def test_status_unverifiable_without_migration_scripts(tmp_path):
    e = memory_engine()
    stamp(e, "anything")
    assert sv.schema_status(e, tmp_path).state == "unverifiable"


def test_status_unverifiable_when_the_database_cannot_be_read(tmp_path):
    e = create_engine(f"sqlite+pysqlite:///{tmp_path / 'missing-dir' / 'x.db'}")
    assert sv.schema_status(e, MIGRATIONS).state == "unverifiable"


def test_migrations_dir_prefers_the_environment_variable(monkeypatch, tmp_path):
    (tmp_path / "versions").mkdir()
    monkeypatch.setenv("HOMEREACH_MIGRATIONS_DIR", str(tmp_path))
    assert sv.migrations_dir() == tmp_path
    monkeypatch.setenv("HOMEREACH_MIGRATIONS_DIR", str(tmp_path / "nope"))
    assert sv.migrations_dir() is not None  # falls back to ./migrations or the source checkout


def test_describe_names_revisions_only():
    head, older = revisions()
    e = memory_engine()
    stamp(e, older)
    text_ = sv.schema_status(e, MIGRATIONS).describe()
    assert older in text_ and head in text_


# ---- startup refusal -----------------------------------------------------------------------------------------------
def prod_settings() -> Settings:
    return Settings(env="production", database_url="postgresql+psycopg://svc@db.internal/homereach", allowed_origins=(),
                    key_source="files", keys_dir=shared_key_dir(),
                    identity="oidc", oidc_issuer="https://idp.example.org", oidc_audience="homereach-api",
                    oidc_jwks_url="https://idp.example.org/jwks.json", oidc_role_map='{"coordinators": "coordinator"}',
                    epoch_seen_file=EPOCH_SEEN_FILE)


def test_production_refuses_to_start_when_schema_is_not_at_head():
    head, older = revisions()
    for revision in (None, older):
        e = memory_engine()
        stamp(e, revision)
        with pytest.raises(RuntimeError, match="not at the expected version"):
            create_app(prod_settings(), engine=e)


def test_production_starts_when_schema_is_at_head():
    head, _ = revisions()
    e = memory_engine()
    stamp(e, head)
    assert create_app(prod_settings(), engine=e) is not None


def test_development_does_not_require_alembic_history():
    assert Env().app is not None  # SQLite dev/test builds its schema directly


def test_schema_check_can_be_forced_either_way():
    e = memory_engine()
    stamp(e, None)
    with pytest.raises(RuntimeError, match="not at the expected version"):
        create_app(Settings(env="dev", database_url="sqlite+pysqlite://"), engine=e, check_schema=True)
    create_app(prod_settings(), engine=memory_engine(), check_schema=False)


# ---- liveness and readiness ----------------------------------------------------------------------------------------
def test_healthz_does_not_depend_on_the_database():
    env = Env()
    env.app.state.engine = create_engine("sqlite+pysqlite:////no/such/dir/x.db")  # every connection fails
    r = env.client.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_readyz_reports_ready_with_a_healthy_dependency_set():
    r = Env().client.get("/readyz")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["checks"] == {"database": "ok", "schema": "skipped", "recovery_epoch": "ok", "keys": "ok", "model": "skipped"}
    assert r.headers["cache-control"] == "no-store"


def test_readyz_is_unauthenticated_and_not_in_the_api_contract():
    env = Env()
    assert env.client.get("/readyz").status_code == 200
    assert "/readyz" not in env.client.get("/api/openapi.json").json()["paths"]


def test_readyz_fails_without_leaking_details_when_the_database_is_down():
    env = Env()
    env.app.state.engine = create_engine("sqlite+pysqlite:////no/such/dir/secret-name.db")
    r = env.client.get("/readyz")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"] == "fail" and body["checks"]["schema"] == "fail" and body["checks"]["recovery_epoch"] == "fail"
    assert "secret-name" not in r.text and "no/such" not in r.text and "sqlite" not in r.text.lower()


def test_readyz_fails_when_the_recovery_epoch_cannot_be_read(monkeypatch):
    env = Env()

    def boom(*a, **k):
        raise RuntimeError("table is locked")

    monkeypatch.setattr("homereach.api.readiness.epoch.stored_epoch", boom)
    r = env.client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["recovery_epoch"] == "fail" and r.json()["checks"]["database"] == "ok"
    assert "locked" not in r.text


def test_readyz_fails_when_the_model_is_required_but_not_loaded():
    env = Env()
    env.app.state.settings = dataclasses.replace(env.app.state.settings, enable_pilot_prediction=True)
    env.app.state.model = None
    r = env.client.get("/readyz")
    assert r.status_code == 503 and r.json()["checks"]["model"] == "fail"
