from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import urlparse

# "production" is the only hardened value. A staging environment should also run with env=production so that it is tested
# with the same refusals. Any other spelling (for example "prod") is rejected rather than silently running unhardened.
ENVIRONMENTS = ("dev", "test", "production")
MIN_PRODUCTION_KEY_BYTES = 32
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}

def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be an integer") from None


def _env_origins(default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get("HOMEREACH_ALLOWED_ORIGINS")
    if raw is None:
        return default
    return tuple(o.strip() for o in raw.split(",") if o.strip())


def _origin_problem(origin: str) -> str | None:
    """Why an origin is not acceptable in production, or None."""
    parsed = urlparse(origin)
    if parsed.scheme != "https":
        return f"allowed origin '{origin}' must use https"
    if not parsed.hostname or parsed.path not in ("", "/") or parsed.query or parsed.fragment or "*" in origin:
        return f"allowed origin '{origin}' must be a plain https origin (scheme, host and optional port)"
    if parsed.hostname in _LOCAL_HOSTS:
        return f"allowed origin '{origin}' is a local address"
    return None


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.environ.get("HOMEREACH_DATABASE_URL", "sqlite+pysqlite:///./homereach-dev.sqlite"))
    env: str = field(default_factory=lambda: os.environ.get("HOMEREACH_ENV", "dev"))
    auth_key: bytes = field(default_factory=lambda: os.environ.get("HOMEREACH_AUTH_KEY", "dev-only-auth-key").encode())
    audit_key: bytes = field(default_factory=lambda: os.environ.get("HOMEREACH_AUDIT_HMAC_KEY", "dev-only-audit-key").encode())
    lease_key: bytes = field(default_factory=lambda: os.environ.get("HOMEREACH_LEASE_KEY", "dev-only-lease-key").encode())
    # Browser origins allowed to make state-changing requests. Same-host requests are always allowed. Comma-separated in the environment.
    allowed_origins: tuple[str, ...] = field(default_factory=lambda: _env_origins(("http://localhost:5173", "http://127.0.0.1:5173")))
    idempotency_ttl_hours: int = field(default_factory=lambda: _env_int("HOMEREACH_IDEMPOTENCY_TTL_HOURS", 48))
    max_body_bytes: int = field(default_factory=lambda: _env_int("HOMEREACH_MAX_BODY_BYTES", 64 * 1024))
    max_string_chars: int = field(default_factory=lambda: _env_int("HOMEREACH_MAX_STRING_CHARS", 600))
    command_rate_per_minute: int = field(default_factory=lambda: _env_int("HOMEREACH_COMMAND_RATE_PER_MINUTE", 30))
    prediction_rate_per_minute: int = field(default_factory=lambda: _env_int("HOMEREACH_PREDICTION_RATE_PER_MINUTE", 20))
    evaluation_report: str = field(default_factory=lambda: os.environ.get("HOMEREACH_EVALUATION_REPORT", "docs/evaluation/report.json"))
    registry_dir: str = field(default_factory=lambda: os.environ.get("HOMEREACH_REGISTRY_DIR", "science/artifacts/registry"))
    enable_pilot_prediction: bool = field(default_factory=lambda: os.environ.get("HOMEREACH_ENABLE_PILOT_PREDICTION", "0") == "1")
    # shadow: scores are computed and stored but never shown; display: eligible roles may view (still subject to holdout/validity)
    score_display_mode: str = field(default_factory=lambda: os.environ.get("HOMEREACH_SCORE_DISPLAY_MODE", "shadow"))
    job_key: bytes = field(default_factory=lambda: os.environ.get("HOMEREACH_JOB_KEY", "dev-only-job-key").encode())
    score_ttl_hours: int = 24
    # JSON object of retention days per record class, e.g. '{"outbox_event": 30}'. No defaults: unlisted classes are never purged.
    retention_days: str = field(default_factory=lambda: os.environ.get("HOMEREACH_RETENTION_DAYS", ""))
    # Optional FLOOR for the recovery epoch. The authoritative value lives in the database (see persistence/epoch.py);
    # this can only raise the bar, never lower it (docs/runbooks/backup-restore.md).
    recovery_epoch: int = field(default_factory=lambda: _env_int("HOMEREACH_RECOVERY_EPOCH", 0))

    def validate_for_production(self) -> None:
        """Fail at startup, not at first use. Basic sanity applies everywhere; the hardening below applies when env == production."""
        from homereach.retention.purge import RetentionPolicy

        RetentionPolicy.from_env_value(self.retention_days)  # a malformed policy fails at startup, not at purge time
        if self.env not in ENVIRONMENTS:
            raise RuntimeError(f"HOMEREACH_ENV must be one of {', '.join(ENVIRONMENTS)} (got '{self.env}'); staging should use production")
        if self.score_display_mode not in ("shadow", "display"):
            raise RuntimeError("score_display_mode must be 'shadow' or 'display'")
        for name in ("idempotency_ttl_hours", "max_body_bytes", "max_string_chars", "command_rate_per_minute", "prediction_rate_per_minute"):
            if getattr(self, name) < 1:
                raise RuntimeError(f"{name} must be at least 1")
        if self.recovery_epoch < 0:
            raise RuntimeError("recovery_epoch must not be negative")
        if self.env != "production":
            return

        keys = {"auth": self.auth_key, "audit": self.audit_key, "lease": self.lease_key, "job": self.job_key}
        problems: list[str] = []
        if any(k.startswith(b"dev-only") for k in keys.values()):
            problems.append("development keys are not allowed in production")
        short = sorted(n for n, k in keys.items() if len(k) < MIN_PRODUCTION_KEY_BYTES)
        if short:
            problems.append(f"keys must be at least {MIN_PRODUCTION_KEY_BYTES} bytes: {', '.join(short)}")
        if len(set(keys.values())) < len(keys):
            problems.append("auth, audit, lease and job keys must all be different")
        if urlparse(self.database_url).scheme.split("+")[0] not in ("postgresql", "postgres"):
            problems.append("production requires a PostgreSQL database (SQLite is for local development and tests)")
        problems.extend(p for o in self.allowed_origins if (p := _origin_problem(o)) is not None)
        if problems:
            raise RuntimeError("; ".join(problems))
