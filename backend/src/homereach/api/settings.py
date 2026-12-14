from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from homereach.observability.logs import LOG_FORMATS
from homereach.security.keyring import (
    BaseRing,
    KeyRing,
    KeyringError,
    KeyStore,
    dir_fingerprint,
    load_rings_dir,
)


# "production" is the only hardened value. A staging environment should also run with env=production so that it is tested
# with the same refusals. Any other spelling (for example "prod") is rejected rather than silently running unhardened.
def _scheduler_mode() -> str:
    """`HOMEREACH_SCHEDULER`. Empty, 0 and off are off. 1 is on. Anything else fails at startup."""
    raw = os.environ.get("HOMEREACH_SCHEDULER", "off").strip().lower()
    if raw in ("", "0", "off"):
        return "off"
    if raw in ("1", "on"):
        return "on"
    return raw


def _retention_days() -> str:
    """Unset means the working periods. A set-but-empty value stays empty, so a deployment can still refuse to purge."""
    raw = os.environ.get("HOMEREACH_RETENTION_DAYS")
    if raw is not None:
        return raw
    from homereach.retention.purge import standard_env_value

    return standard_env_value()


ENVIRONMENTS = ("dev", "test", "production")
IDENTITY_MODES = ("dev-token", "oidc")
KEY_SOURCES = ("env", "files")
RATE_LIMIT_STORES = ("memory", "database")
AUDIT_FULL_PASS_MODES = ("scrape", "job")
# Variables that would put key material in the process environment. Production refuses them (ID-2): keys come from mounted files.
KEY_ENV_VARS = ("HOMEREACH_AUTH_KEY", "HOMEREACH_AUDIT_HMAC_KEY", "HOMEREACH_LEASE_KEY", "HOMEREACH_JOB_KEY", "HOMEREACH_REGISTRY_SIGNING_KEY")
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
    # Where signing keys come from (ID-2). "env" is the single-key development arrangement above; "files" reads key rings with key ids
    # from a directory of mounted secrets and is required in production. Reference: docs/adr/0005-key-management.md.
    key_source: str = field(default_factory=lambda: os.environ.get("HOMEREACH_KEY_SOURCE", "env"))
    keys_dir: str = field(default_factory=lambda: os.environ.get("HOMEREACH_KEYS_DIR", ""))
    # Seconds between checks of the key files for a rotation (files source only). 0 turns reloading off: keys are read at startup.
    key_reload_seconds: int = field(default_factory=lambda: _env_int("HOMEREACH_KEY_RELOAD_SECONDS", 5))
    # Operations telemetry (OPS-5). `/metrics` exists only when a token is set; scrapers send it as a bearer token. Empty = off.
    metrics_token: str = field(default_factory=lambda: os.environ.get("HOMEREACH_METRICS_TOKEN", ""))
    # "json" (one object per line, redacted) or "text". Empty means json in production and text elsewhere.
    log_format: str = field(default_factory=lambda: os.environ.get("HOMEREACH_LOG_FORMAT", ""))
    # Browser origins allowed to make state-changing requests. Same-host requests are always allowed. Comma-separated in the environment.
    allowed_origins: tuple[str, ...] = field(default_factory=lambda: _env_origins(("http://localhost:5173", "http://127.0.0.1:5173")))
    idempotency_ttl_hours: int = field(default_factory=lambda: _env_int("HOMEREACH_IDEMPOTENCY_TTL_HOURS", 48))
    max_body_bytes: int = field(default_factory=lambda: _env_int("HOMEREACH_MAX_BODY_BYTES", 64 * 1024))
    max_string_chars: int = field(default_factory=lambda: _env_int("HOMEREACH_MAX_STRING_CHARS", 600))
    command_rate_per_minute: int = field(default_factory=lambda: _env_int("HOMEREACH_COMMAND_RATE_PER_MINUTE", 30))
    prediction_rate_per_minute: int = field(default_factory=lambda: _env_int("HOMEREACH_PREDICTION_RATE_PER_MINUTE", 20))
    # Capacity (OPS-10). The connection pool is sized in the settings below. `max_inflight` is how many requests are worked on at
    # once; the rest wait up to `admission_wait_seconds` and are then refused with 503 `server_busy`. 0 means "half the pool", because a
    # denied request needs a second connection while it holds the first. Why this exists: docs/load-testing.md ("What the first
    # measurements found"); without it a burst past capacity stalls the whole process instead of being shed.
    db_pool_size: int = field(default_factory=lambda: _env_int("HOMEREACH_DB_POOL_SIZE", 10))
    db_max_overflow: int = field(default_factory=lambda: _env_int("HOMEREACH_DB_MAX_OVERFLOW", 20))
    db_pool_timeout_seconds: int = field(default_factory=lambda: _env_int("HOMEREACH_DB_POOL_TIMEOUT_SECONDS", 10))
    max_inflight: int = field(default_factory=lambda: _env_int("HOMEREACH_MAX_INFLIGHT", 0))
    admission_wait_seconds: int = field(default_factory=lambda: _env_int("HOMEREACH_ADMISSION_WAIT_SECONDS", 2))
    # The worklist is returned a page at a time (OPS-10): how many referrals a page holds when the caller does not say, and the most a caller
    # may ask for. The summary always covers the whole open queue. Kept at 50 and 200 (docs/governance/owner-decisions.md).
    workspace_page_size: int = field(default_factory=lambda: _env_int("HOMEREACH_WORKSPACE_PAGE_SIZE", 50))
    workspace_page_max: int = field(default_factory=lambda: _env_int("HOMEREACH_WORKSPACE_PAGE_MAX", 200))
    # Where rate-limit counts live (OPS-4): "database" is shared by every instance and survives restarts; "memory" is per process.
    # Empty means database on PostgreSQL and memory on SQLite (local development). Production requires database.
    rate_limit_store: str = field(default_factory=lambda: os.environ.get("HOMEREACH_RATE_LIMIT_STORE", ""))
    # Where the periodic full pass over the audit chain runs (OPS-5): "scrape" (inside the metrics scrape that is due, the default) or
    # "job" (python -m homereach.audit.fullpass run, on a schedule; the scrape then only checks the records after the job's result,
    # and the integrity SLI reads as unmeasured when the job's last result is older than the maximum age).
    audit_full_pass: str = field(default_factory=lambda: os.environ.get("HOMEREACH_AUDIT_FULL_PASS", "scrape"))
    audit_full_pass_max_age_hours: int = field(default_factory=lambda: _env_int("HOMEREACH_AUDIT_FULL_PASS_MAX_AGE_HOURS", 12))
    evaluation_report: str = field(default_factory=lambda: os.environ.get("HOMEREACH_EVALUATION_REPORT", "docs/evaluation/report.json"))
    registry_dir: str = field(default_factory=lambda: os.environ.get("HOMEREACH_REGISTRY_DIR", "app/science/artifacts/registry"))
    enable_pilot_prediction: bool = field(default_factory=lambda: os.environ.get("HOMEREACH_ENABLE_PILOT_PREDICTION", "0") == "1")
    # shadow: scores are computed and stored but never shown; display: eligible roles may view (still subject to holdout/validity)
    score_display_mode: str = field(default_factory=lambda: os.environ.get("HOMEREACH_SCORE_DISPLAY_MODE", "shadow"))
    job_key: bytes = field(default_factory=lambda: os.environ.get("HOMEREACH_JOB_KEY", "dev-only-job-key").encode())
    score_ttl_hours: int = 24
    # JSON object of retention days per record class. Unset means the working periods in retention/purge.py
    # (docs/governance/owner-decisions.md). An empty string configures nothing, and the purge then refuses to execute.
    retention_days: str = field(default_factory=lambda: _retention_days())
    # Optional FLOOR for the recovery epoch. The authoritative value lives in the database (see persistence/epoch.py);
    # this can only raise the bar, never lower it (docs/runbooks/backup-restore.md).
    recovery_epoch: int = field(default_factory=lambda: _env_int("HOMEREACH_RECOVERY_EPOCH", 0))
    # Highest epoch this deployment has used, stored in a file that a database restore does not replace. Empty in local
    # development (the process memory and the floor still apply). Production requires it.
    epoch_seen_file: str = field(default_factory=lambda: os.environ.get("HOMEREACH_EPOCH_SEEN_FILE", ""))
    # One job tick for a host (`python -m homereach.scheduler`). Off does nothing. On reads claim files and runs one pass.
    scheduler: str = field(default_factory=lambda: _scheduler_mode())
    scheduler_claims: str = field(default_factory=lambda: os.environ.get("HOMEREACH_SCHEDULER_CLAIMS", ""))
    # Identity (ID-1). "dev-token" is the local HS256 port and is refused in production; "oidc" validates the organisation's
    # identity-provider tokens. Reference: docs/configuration.md and docs/adr/0004-oidc-identity.md.
    identity: str = field(default_factory=lambda: os.environ.get("HOMEREACH_IDENTITY", "dev-token"))
    oidc_issuer: str = field(default_factory=lambda: os.environ.get("HOMEREACH_OIDC_ISSUER", ""))
    oidc_audience: str = field(default_factory=lambda: os.environ.get("HOMEREACH_OIDC_AUDIENCE", ""))
    oidc_jwks_url: str = field(default_factory=lambda: os.environ.get("HOMEREACH_OIDC_JWKS_URL", ""))
    oidc_algorithms: str = field(default_factory=lambda: os.environ.get("HOMEREACH_OIDC_ALGORITHMS", "RS256,ES256"))
    oidc_tenant_claim: str = field(default_factory=lambda: os.environ.get("HOMEREACH_OIDC_TENANT_CLAIM", "tenant"))
    oidc_roles_claim: str = field(default_factory=lambda: os.environ.get("HOMEREACH_OIDC_ROLES_CLAIM", "roles"))
    oidc_role_map: str = field(default_factory=lambda: os.environ.get("HOMEREACH_OIDC_ROLE_MAP", ""))
    oidc_require_mfa: bool = field(default_factory=lambda: os.environ.get("HOMEREACH_OIDC_REQUIRE_MFA", "1") != "0")
    oidc_mfa_amr: str = field(default_factory=lambda: os.environ.get("HOMEREACH_OIDC_MFA_AMR", "mfa"))
    oidc_leeway_seconds: int = field(default_factory=lambda: _env_int("HOMEREACH_OIDC_LEEWAY_SECONDS", 60))
    oidc_max_token_lifetime_seconds: int = field(default_factory=lambda: _env_int("HOMEREACH_OIDC_MAX_TOKEN_LIFETIME_SECONDS", 3600))
    # Empty means back-channel logout is off. When set, it is the audience of the provider's logout token (the browser client id).
    oidc_client_id: str = field(default_factory=lambda: os.environ.get("HOMEREACH_OIDC_CLIENT_ID", ""))

    @property
    def effective_max_inflight(self) -> int:
        return self.max_inflight or max(1, (self.db_pool_size + self.db_max_overflow) // 2)

    @property
    def effective_rate_limit_store(self) -> str:
        postgres = urlparse(self.database_url).scheme.split("+")[0] in ("postgresql", "postgres")
        return self.rate_limit_store or ("database" if postgres else "memory")

    @property
    def effective_log_format(self) -> str:
        return self.log_format or ("json" if self.env == "production" else "text")

    def oidc_config(self):
        """The validated OIDC configuration. Raises ValueError naming the problem, never echoing configured values."""
        from .oidc import OidcConfig

        try:
            role_map = json.loads(self.oidc_role_map) if self.oidc_role_map.strip() else {}
        except json.JSONDecodeError:
            raise ValueError("HOMEREACH_OIDC_ROLE_MAP must be a JSON object of text to text") from None
        if not isinstance(role_map, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in role_map.items()):
            raise ValueError("HOMEREACH_OIDC_ROLE_MAP must be a JSON object of text to text")
        split = lambda s: tuple(x.strip() for x in s.split(",") if x.strip())  # noqa: E731
        return OidcConfig(
            issuer=self.oidc_issuer, audience=self.oidc_audience, jwks_url=self.oidc_jwks_url, role_map=role_map,
            algorithms=split(self.oidc_algorithms), tenant_claim=self.oidc_tenant_claim, roles_claim=self.oidc_roles_claim,
            require_mfa=self.oidc_require_mfa, mfa_amr=frozenset(split(self.oidc_mfa_amr)),
            leeway_seconds=self.oidc_leeway_seconds, max_token_lifetime_seconds=self.oidc_max_token_lifetime_seconds,
        )

    def _ring_purposes(self) -> tuple[str, ...]:
        return ("audit", "lease", "job", "artifact") if self.enable_pilot_prediction else ("audit", "lease", "job")

    def load_keyrings(self) -> dict[str, BaseRing]:
        """One key ring per purpose. Raises RuntimeError naming the problem (key ids and purposes only, never key material)."""
        from homereach.scoring.artifact import signing_key

        if self.key_source == "env":
            return {
                "audit": KeyRing.single("audit", self.audit_key), "lease": KeyRing.single("lease", self.lease_key),
                "job": KeyRing.single("job", self.job_key), "artifact": KeyRing.single("artifact", signing_key()),
            }
        if not self.keys_dir.strip():
            raise RuntimeError("HOMEREACH_KEYS_DIR is required when HOMEREACH_KEY_SOURCE=files")
        try:
            return load_rings_dir(self.keys_dir, self._ring_purposes())
        except KeyringError as exc:
            raise RuntimeError(f"key rings: {exc}") from None
    def ring_problems(self, rings: dict[str, BaseRing]) -> list[str]:
        """What is wrong with these rings for production. Checked at startup and again before any reload is applied."""
        problems: list[str] = []
        material = [(p, kid, m) for p, ring in rings.items() for kid, m in ring.material_for_checks()]
        if any(m.startswith(b"dev-only") for _, _, m in material):
            problems.append("development keys are not allowed in production")
        if len({m for _, _, m in material}) < len(material):
            problems.append("every key in every ring must be different (a key must not be reused across purposes or ids)")
        job = rings.get("job")
        if job is not None and (job.algorithm != "ed25519" or job.can_sign):
            problems.append("job claims must be checked with a public-key (Ed25519) ring that cannot sign; "
                            "the private key belongs to the claim issuer only (python -m homereach.security.claims)")
        artifact = rings.get("artifact")
        if artifact is not None and (artifact.algorithm != "ed25519" or artifact.can_sign):
            problems.append("model artifacts must be checked with a public-key (Ed25519) ring that cannot sign; "
                            "the private key belongs to the release pipeline only (python -m homereach.scoring.release)")
        return problems

    def key_store(self) -> KeyStore:
        """The live key rings. With the files source they are re-read when the files change (HOMEREACH_KEY_RELOAD_SECONDS)."""
        def load() -> dict[str, BaseRing]:
            rings = self.load_keyrings()
            if self.env == "production":
                problems = self.ring_problems(rings)
                if problems:
                    raise RuntimeError("; ".join(problems))
            return rings

        watch = self.key_source == "files" and self.key_reload_seconds > 0
        fingerprint = (lambda: dir_fingerprint(self.keys_dir, self._ring_purposes())) if watch else None
        return KeyStore(load, fingerprint, min_interval=float(self.key_reload_seconds))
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
        if self.key_reload_seconds < 0:
            raise RuntimeError("key_reload_seconds must not be negative")
        if self.db_pool_size < 1 or self.db_max_overflow < 0 or self.db_pool_timeout_seconds < 1:
            raise RuntimeError("HOMEREACH_DB_POOL_SIZE and HOMEREACH_DB_POOL_TIMEOUT_SECONDS must be at least 1 and HOMEREACH_DB_MAX_OVERFLOW not negative")
        if not 1 <= self.workspace_page_size <= self.workspace_page_max <= 1000:
            raise RuntimeError("HOMEREACH_WORKSPACE_PAGE_SIZE must be at least 1 and no more than HOMEREACH_WORKSPACE_PAGE_MAX, which is at most 1000")
        if self.max_inflight < 0 or self.admission_wait_seconds < 0:
            raise RuntimeError("HOMEREACH_MAX_INFLIGHT and HOMEREACH_ADMISSION_WAIT_SECONDS must not be negative")
        if self.max_inflight * 2 > self.db_pool_size + self.db_max_overflow:
            raise RuntimeError("HOMEREACH_MAX_INFLIGHT must be at most half of HOMEREACH_DB_POOL_SIZE plus HOMEREACH_DB_MAX_OVERFLOW: "
                               "requests that are waiting for a worker would otherwise hold the connections the running ones need")
        if self.rate_limit_store not in ("", *RATE_LIMIT_STORES):
            raise RuntimeError(f"HOMEREACH_RATE_LIMIT_STORE must be one of {', '.join(RATE_LIMIT_STORES)} (or empty)")
        if self.audit_full_pass not in AUDIT_FULL_PASS_MODES:
            raise RuntimeError(f"HOMEREACH_AUDIT_FULL_PASS must be one of {', '.join(AUDIT_FULL_PASS_MODES)}")
        if self.audit_full_pass_max_age_hours < 1:
            raise RuntimeError("HOMEREACH_AUDIT_FULL_PASS_MAX_AGE_HOURS must be at least 1")
        if self.log_format not in ("", *LOG_FORMATS):
            raise RuntimeError(f"HOMEREACH_LOG_FORMAT must be one of {', '.join(LOG_FORMATS)} (or empty)")
        if self.metrics_token and self.env == "production" and (len(self.metrics_token) < MIN_PRODUCTION_KEY_BYTES
                                                                 or self.metrics_token.startswith("dev-only")):
            raise RuntimeError(f"HOMEREACH_METRICS_TOKEN must be at least {MIN_PRODUCTION_KEY_BYTES} characters and not a development value")
        if self.recovery_epoch < 0:
            raise RuntimeError("recovery_epoch must not be negative")
        if self.scheduler not in ("off", "on"):
            raise RuntimeError("HOMEREACH_SCHEDULER must be off or on")
        if self.epoch_seen_file:
            seen_path = Path(self.epoch_seen_file)
            if not seen_path.is_absolute() or not seen_path.name or seen_path.name in (".", ".."):
                raise RuntimeError("HOMEREACH_EPOCH_SEEN_FILE must be an absolute path to a file")
            if not seen_path.parent.is_dir():
                raise RuntimeError("HOMEREACH_EPOCH_SEEN_FILE directory does not exist")
        if self.identity not in IDENTITY_MODES:
            raise RuntimeError(f"HOMEREACH_IDENTITY must be one of {', '.join(IDENTITY_MODES)}")
        raw_client = self.oidc_client_id
        if raw_client != "" and (len(raw_client) > 200 or any(ord(c) < 33 or ord(c) > 126 for c in raw_client)):
            raise RuntimeError("HOMEREACH_OIDC_CLIENT_ID must be empty or one visible token of at most 200 characters")
        if self.identity == "oidc":
            try:
                self.oidc_config()
            except ValueError as exc:
                raise RuntimeError(str(exc)) from None
        if self.key_source not in KEY_SOURCES:
            raise RuntimeError(f"HOMEREACH_KEY_SOURCE must be one of {', '.join(KEY_SOURCES)}")
        ring_problem: str | None = None
        rings: dict[str, KeyRing] = {}
        if self.key_source == "files":
            try:
                rings = self.load_keyrings()
            except RuntimeError as exc:
                ring_problem = str(exc)
        if self.env != "production":
            if ring_problem:
                raise RuntimeError(ring_problem)
            return

        problems: list[str] = []
        from homereach.domain.openwork import production_display_problem

        if (display_problem := production_display_problem(self.score_display_mode)) is not None:
            problems.append(display_problem)
        if self.identity != "oidc":
            problems.append("production requires HOMEREACH_IDENTITY=oidc (the development token provider is for local use only)")
        else:
            for name, url in (("issuer", self.oidc_issuer), ("jwks url", self.oidc_jwks_url)):
                if urlparse(url).scheme != "https":
                    problems.append(f"oidc {name} must use https")
            if not self.oidc_require_mfa:
                problems.append("production requires HOMEREACH_OIDC_REQUIRE_MFA to stay on")
        # Keys (ID-2): rings loaded from mounted files, never from the environment.
        if self.key_source != "files":
            problems.append("production requires HOMEREACH_KEY_SOURCE=files (key rings from mounted secrets, not the environment)")
        in_env = [n for n in KEY_ENV_VARS if os.environ.get(n)]
        if in_env:
            problems.append(f"key material must not be in the environment; remove {', '.join(in_env)}")
        if ring_problem:
            problems.append(ring_problem)
        problems.extend(self.ring_problems(rings))
        if urlparse(self.database_url).scheme.split("+")[0] not in ("postgresql", "postgres"):
            problems.append("production requires a PostgreSQL database (SQLite is for local development and tests)")
        if not self.epoch_seen_file:
            problems.append("production requires HOMEREACH_EPOCH_SEEN_FILE so a restart still detects an older restored epoch")
        if self.effective_rate_limit_store != "database":
            problems.append("production requires HOMEREACH_RATE_LIMIT_STORE=database (rate limits must hold across instances and restarts)")
        problems.extend(p for o in self.allowed_origins if (p := _origin_problem(o)) is not None)
        if problems:
            raise RuntimeError("; ".join(problems))
