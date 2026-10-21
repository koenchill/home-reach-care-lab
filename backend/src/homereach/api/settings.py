from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.environ.get("HOMEREACH_DATABASE_URL", "sqlite+pysqlite:///./homereach-dev.sqlite"))
    env: str = field(default_factory=lambda: os.environ.get("HOMEREACH_ENV", "dev"))
    auth_key: bytes = field(default_factory=lambda: os.environ.get("HOMEREACH_AUTH_KEY", "dev-only-auth-key").encode())
    audit_key: bytes = field(default_factory=lambda: os.environ.get("HOMEREACH_AUDIT_HMAC_KEY", "dev-only-audit-key").encode())
    lease_key: bytes = field(default_factory=lambda: os.environ.get("HOMEREACH_LEASE_KEY", "dev-only-lease-key").encode())
    allowed_origins: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")
    idempotency_ttl_hours: int = field(default_factory=lambda: int(os.environ.get("HOMEREACH_IDEMPOTENCY_TTL_HOURS", "48")))
    max_body_bytes: int = 64 * 1024
    max_string_chars: int = 600
    command_rate_per_minute: int = 30
    prediction_rate_per_minute: int = 20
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
    recovery_epoch: int = field(default_factory=lambda: int(os.environ.get("HOMEREACH_RECOVERY_EPOCH", "0")))

    def validate_for_production(self) -> None:
        from homereach.retention.purge import RetentionPolicy

        RetentionPolicy.from_env_value(self.retention_days)  # a malformed policy fails at startup, not at purge time
        if self.score_display_mode not in ("shadow", "display"):
            raise RuntimeError("score_display_mode must be 'shadow' or 'display'")
        if self.env == "production" and any(
            k.startswith(b"dev-only") for k in (self.auth_key, self.audit_key, self.lease_key, self.job_key)
        ):
            raise RuntimeError("development keys are not allowed in production")
