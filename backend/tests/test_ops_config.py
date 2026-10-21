"""OPS-7: production configuration refusals and parsing; the settings reference stays complete."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from homereach.api.settings import Settings

BACKEND = Path(__file__).resolve().parents[1]
DOC = BACKEND.parent / "docs" / "configuration.md"


def prod(**changes) -> Settings:
    base = {
        "env": "production",
        "database_url": "postgresql+psycopg://svc@db.internal/homereach",
        "allowed_origins": ("https://app.example.org",),
        "auth_key": b"a" * 32, "audit_key": b"b" * 32, "lease_key": b"c" * 32, "job_key": b"d" * 32,
    }
    return Settings(**{**base, **changes})


def test_valid_production_settings_pass():
    prod().validate_for_production()
    prod(allowed_origins=()).validate_for_production()  # same-origin only is allowed
    prod(allowed_origins=("https://app.example.org:8443",)).validate_for_production()


@pytest.mark.parametrize(("change", "message"), [
    ({"database_url": "sqlite+pysqlite:///./x.sqlite"}, "PostgreSQL"),
    ({"database_url": "sqlite+pysqlite://"}, "PostgreSQL"),
    ({"auth_key": b"dev-only-auth-key" + b"x" * 20}, "development keys"),
    ({"audit_key": b"short"}, "at least 32 bytes: audit"),
    ({"job_key": b"a" * 32}, "must all be different"),
    ({"allowed_origins": ("http://app.example.org",)}, "must use https"),
    ({"allowed_origins": ("https://localhost:5173",)}, "local address"),
    ({"allowed_origins": ("https://127.0.0.1",)}, "local address"),
    ({"allowed_origins": ("https://*.example.org",)}, "plain https origin"),
    ({"allowed_origins": ("https://app.example.org/path",)}, "plain https origin"),
])
def test_production_refuses_unsafe_settings(change, message):
    with pytest.raises(RuntimeError, match=message):
        prod(**change).validate_for_production()


def test_production_reports_every_problem_at_once():
    with pytest.raises(RuntimeError) as e:
        prod(database_url="sqlite+pysqlite://", allowed_origins=("http://localhost",), audit_key=b"x").validate_for_production()
    msg = str(e.value)
    assert "PostgreSQL" in msg and "must use https" in msg and "at least 32 bytes" in msg
    assert "postgresql" not in msg.replace("PostgreSQL", "")  # names the problem, never echoes configured values


@pytest.mark.parametrize("env", ["prod", "staging", "Production", ""])
def test_unknown_environment_is_rejected_not_treated_as_dev(env):
    with pytest.raises(RuntimeError, match="HOMEREACH_ENV must be one of"):
        Settings(env=env).validate_for_production()


def test_development_defaults_still_start():
    Settings().validate_for_production()
    Settings(env="test").validate_for_production()


@pytest.mark.parametrize("name", ["max_body_bytes", "max_string_chars", "command_rate_per_minute",
                                  "prediction_rate_per_minute", "idempotency_ttl_hours"])
def test_limits_must_be_positive(name):
    with pytest.raises(RuntimeError, match=f"{name} must be at least 1"):
        Settings(**{name: 0}).validate_for_production()


def test_environment_overrides_are_read(monkeypatch):
    monkeypatch.setenv("HOMEREACH_ALLOWED_ORIGINS", "https://a.example.org, https://b.example.org ,")
    monkeypatch.setenv("HOMEREACH_MAX_BODY_BYTES", "2048")
    monkeypatch.setenv("HOMEREACH_COMMAND_RATE_PER_MINUTE", "5")
    monkeypatch.setenv("HOMEREACH_PREDICTION_RATE_PER_MINUTE", "7")
    s = Settings()
    assert s.allowed_origins == ("https://a.example.org", "https://b.example.org")
    assert (s.max_body_bytes, s.command_rate_per_minute, s.prediction_rate_per_minute) == (2048, 5, 7)


def test_empty_origin_variable_means_same_origin_only(monkeypatch):
    monkeypatch.setenv("HOMEREACH_ALLOWED_ORIGINS", "")
    assert Settings().allowed_origins == ()


def test_unset_origin_variable_keeps_local_dev_defaults(monkeypatch):
    monkeypatch.delenv("HOMEREACH_ALLOWED_ORIGINS", raising=False)
    assert "http://localhost:5173" in Settings().allowed_origins


def test_non_numeric_limit_fails_clearly(monkeypatch):
    monkeypatch.setenv("HOMEREACH_MAX_BODY_BYTES", "lots")
    with pytest.raises(RuntimeError, match="HOMEREACH_MAX_BODY_BYTES must be an integer"):
        Settings()


def test_every_environment_variable_the_code_reads_is_documented():
    read: set[str] = set()
    for path in [*(BACKEND / "src").rglob("*.py"), BACKEND / "migrations" / "env.py"]:
        read |= set(re.findall(r"HOMEREACH_[A-Z0-9_]+", path.read_text(encoding="utf-8")))
    documented = set(re.findall(r"HOMEREACH_[A-Z0-9_]+", DOC.read_text(encoding="utf-8")))
    assert read, "scan found no variables; the test is broken"
    assert not read - documented, f"add to docs/configuration.md: {sorted(read - documented)}"
    assert not documented - read, f"documented but not read by the code: {sorted(documented - read)}"
