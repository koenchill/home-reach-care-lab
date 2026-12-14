"""OPS-7: production configuration refusals and parsing; the settings reference stays complete."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from homereach.api.settings import Settings

from .keyfiles import EPOCH_SEEN_FILE, shared_key_dir

BACKEND = Path(__file__).resolve().parents[1]
DOC = BACKEND.parent / "docs" / "configuration.md"


ROLE_MAP = '{"coordinators": "coordinator", "admins": "platform_admin"}'


def prod(**changes) -> Settings:
    base = {
        "env": "production",
        "database_url": "postgresql+psycopg://svc@db.internal/homereach",
        "allowed_origins": ("https://app.example.org",),
        "key_source": "files", "keys_dir": shared_key_dir(),
        "identity": "oidc", "oidc_issuer": "https://idp.example.org", "oidc_audience": "homereach-api",
        "oidc_jwks_url": "https://idp.example.org/jwks.json", "oidc_role_map": ROLE_MAP,
        "epoch_seen_file": EPOCH_SEEN_FILE,
    }
    return Settings(**{**base, **changes})


def test_valid_production_settings_pass():
    prod().validate_for_production()
    prod(allowed_origins=()).validate_for_production()  # same-origin only is allowed
    prod(allowed_origins=("https://app.example.org:8443",)).validate_for_production()


@pytest.mark.parametrize(("change", "message"), [
    ({"database_url": "sqlite+pysqlite:///./x.sqlite"}, "PostgreSQL"),
    ({"database_url": "sqlite+pysqlite://"}, "PostgreSQL"),
    ({"key_source": "env", "keys_dir": ""}, "HOMEREACH_KEY_SOURCE=files"),
    ({"identity": "dev-token"}, "requires HOMEREACH_IDENTITY=oidc"),
    ({"oidc_issuer": "http://idp.example.org"}, "oidc issuer must use https"),
    ({"oidc_jwks_url": "http://idp.example.org/jwks.json"}, "oidc jwks url must use https"),
    ({"oidc_require_mfa": False}, "REQUIRE_MFA to stay on"),
    ({"oidc_role_map": ""}, "role map is empty"),
    ({"oidc_role_map": '{"robots": "system"}'}, "not a human role"),
    ({"oidc_role_map": '{"x": "superadmin"}'}, "not a human role"),
    ({"oidc_role_map": "not json"}, "must be a JSON object of text to text"),
    ({"oidc_role_map": '["coordinator"]'}, "must be a JSON object of text to text"),
    ({"oidc_algorithms": "HS256"}, "algorithms"),
    ({"oidc_algorithms": "RS256,none"}, "algorithms"),
    ({"oidc_audience": ""}, "audience is required"),
    ({"identity": "saml"}, "HOMEREACH_IDENTITY must be one of"),
    ({"allowed_origins": ("http://app.example.org",)}, "must use https"),
    ({"allowed_origins": ("https://localhost:5173",)}, "local address"),
    ({"allowed_origins": ("https://127.0.0.1",)}, "local address"),
    ({"allowed_origins": ("https://*.example.org",)}, "plain https origin"),
    ({"allowed_origins": ("https://app.example.org/path",)}, "plain https origin"),
    ({"epoch_seen_file": ""}, "HOMEREACH_EPOCH_SEEN_FILE"),
    ({"epoch_seen_file": "epoch-seen"}, "absolute path"),
])
def test_production_refuses_unsafe_settings(change, message):
    with pytest.raises(RuntimeError, match=message):
        prod(**change).validate_for_production()


def test_production_reports_every_problem_at_once():
    with pytest.raises(RuntimeError) as e:
        prod(database_url="sqlite+pysqlite://", allowed_origins=("http://localhost",), keys_dir="/nonexistent").validate_for_production()
    msg = str(e.value)
    assert "PostgreSQL" in msg and "must use https" in msg and "key rings" in msg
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

def test_production_with_oidc_does_not_need_the_development_token_key():
    prod(auth_key=b"short").validate_for_production()  # unused with OIDC, so not checked
    with pytest.raises(RuntimeError, match="requires HOMEREACH_IDENTITY=oidc"):
        prod(identity="dev-token").validate_for_production()


def test_oidc_configuration_is_checked_in_every_environment():
    Settings(env="dev").validate_for_production()  # dev-token default needs nothing
    with pytest.raises(RuntimeError, match="issuer is required"):
        Settings(env="dev", identity="oidc").validate_for_production()
    Settings(env="dev", identity="oidc", oidc_issuer="http://localhost:9000", oidc_audience="a",
             oidc_jwks_url="http://localhost:9000/jwks.json", oidc_role_map=ROLE_MAP).validate_for_production()


def test_oidc_settings_are_read_from_the_environment(monkeypatch):
    for k, v in {"HOMEREACH_IDENTITY": "oidc", "HOMEREACH_OIDC_ISSUER": "https://i.example.org", "HOMEREACH_OIDC_AUDIENCE": "aud",
                 "HOMEREACH_OIDC_JWKS_URL": "https://i.example.org/k", "HOMEREACH_OIDC_ROLE_MAP": ROLE_MAP,
                 "HOMEREACH_OIDC_ALGORITHMS": "ES256, RS256", "HOMEREACH_OIDC_TENANT_CLAIM": "org", "HOMEREACH_OIDC_ROLES_CLAIM": "groups",
                 "HOMEREACH_OIDC_MFA_AMR": "mfa,otp", "HOMEREACH_OIDC_LEEWAY_SECONDS": "30",
                 "HOMEREACH_OIDC_MAX_TOKEN_LIFETIME_SECONDS": "1800"}.items():
        monkeypatch.setenv(k, v)
    cfg = Settings().oidc_config()
    assert cfg.algorithms == ("ES256", "RS256") and cfg.mfa_amr == {"mfa", "otp"}
    assert (cfg.tenant_claim, cfg.roles_claim, cfg.leeway_seconds, cfg.max_token_lifetime_seconds) == ("org", "groups", 30, 1800)
    assert cfg.require_mfa is True
    monkeypatch.setenv("HOMEREACH_OIDC_REQUIRE_MFA", "0")
    assert Settings().oidc_require_mfa is False


def test_configuration_errors_name_the_problem_not_the_value():
    with pytest.raises(RuntimeError) as e:
        prod(oidc_role_map="{secret-looking-value").validate_for_production()
    assert "secret-looking-value" not in str(e.value)


def test_every_environment_variable_the_code_reads_is_documented():
    read: set[str] = set()
    for path in [*(BACKEND / "src").rglob("*.py"), BACKEND / "migrations" / "env.py"]:
        read |= set(re.findall(r"HOMEREACH_[A-Z0-9_]+", path.read_text(encoding="utf-8")))
    documented = set(re.findall(r"HOMEREACH_[A-Z0-9_]+", DOC.read_text(encoding="utf-8")))
    assert read, "scan found no variables; the test is broken"
    assert not read - documented, f"add to docs/configuration.md: {sorted(read - documented)}"
    assert not documented - read, f"documented but not read by the code: {sorted(documented - read)}"
