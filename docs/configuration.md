# Configuration reference

Every setting the backend reads from the environment. A test (`backend/tests/test_ops_config.py`) fails if the code reads a
`HOMEREACH_*` variable that is not listed here.

Rules for production (`HOMEREACH_ENV=production`) are enforced at startup; a violation stops the process with a message
naming the problem, never the value. **Run staging with `HOMEREACH_ENV=production` too**, so it is tested under the same refusals.
Any value other than `dev`, `test` or `production` is rejected (a typo such as `prod` must not silently run without hardening).

Secrets (keys, database URL) come from a secret manager or the platform's secret store, never from the repository or an image.

## Core

| Variable | Default | Production rule |
| --- | --- | --- |
| `HOMEREACH_ENV` | `dev` | One of `dev`, `test`, `production` |
| `HOMEREACH_DATABASE_URL` | local SQLite file | Must be PostgreSQL (`postgresql+psycopg://...`). SQLite is refused |
| `HOMEREACH_MIGRATIONS_DIR` | `./migrations`, then the source checkout | Folder with Alembic `versions/`. If none is found the API cannot verify the schema and refuses to start |

## Keys

| Variable | Default | Production rule |
| --- | --- | --- |
| `HOMEREACH_AUTH_KEY` | `dev-only-auth-key` | At least 32 bytes, not starting with `dev-only`, different from the other three. Dev token port only; replaced by OIDC (ID-1) |
| `HOMEREACH_AUDIT_HMAC_KEY` | `dev-only-audit-key` | Same |
| `HOMEREACH_LEASE_KEY` | `dev-only-lease-key` | Same |
| `HOMEREACH_JOB_KEY` | `dev-only-job-key` | Same |
| `HOMEREACH_REGISTRY_SIGNING_KEY` | development signing key | Model artifacts signed with the development key are refused in production |

## Request limits and browser access

| Variable | Default | Notes |
| --- | --- | --- |
| `HOMEREACH_ALLOWED_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated origins allowed to make state-changing requests. Same-host requests are always allowed. Set to an empty value for same-origin only. Production: each must be plain `https://host[:port]`, no wildcard, no path, no localhost |
| `HOMEREACH_MAX_BODY_BYTES` | `65536` | At least 1 |
| `HOMEREACH_MAX_STRING_CHARS` | `600` | At least 1 |
| `HOMEREACH_COMMAND_RATE_PER_MINUTE` | `30` | At least 1. Per user and **per instance** until a shared limiter exists (OPS-4) |
| `HOMEREACH_PREDICTION_RATE_PER_MINUTE` | `20` | At least 1. Same caveat |
| `HOMEREACH_IDEMPOTENCY_TTL_HOURS` | `48` | At least 1 |

## Data lifecycle and recovery

| Variable | Default | Notes |
| --- | --- | --- |
| `HOMEREACH_RETENTION_DAYS` | empty | JSON object of days per record class. No defaults: an unlisted class is never purged. Set only after compliance approves periods |
| `HOMEREACH_RECOVERY_EPOCH` | `0` | A floor, never the source of truth (that is in the database). Raise it after restoring a backup; see `runbooks/backup-restore.md` |

## Scoring

| Variable | Default | Notes |
| --- | --- | --- |
| `HOMEREACH_ENABLE_PILOT_PREDICTION` | `0` | `1` loads the signed model at startup; a model that fails verification stops the process |
| `HOMEREACH_SCORE_DISPLAY_MODE` | `shadow` | `shadow` or `display`. Keep `shadow` until the gates in `human-gates.md` are signed |
| `HOMEREACH_REGISTRY_DIR` | `science/artifacts/registry` | Folder with the signed model artifact |
| `HOMEREACH_EVALUATION_REPORT` | `docs/evaluation/report.json` | Evaluation report served with the model |

## Health endpoints

| Path | Use | Answers |
| --- | --- | --- |
| `/healthz` | Liveness probe | `200` while the process runs. Never touches the database, so a database outage does not restart healthy processes |
| `/readyz` | Readiness probe | `200` only when the database answers, the schema is at the Alembic head, the recovery epoch is readable and (if enabled) the model is loaded. Otherwise `503` with ok/fail per check and no detail |

## Deploy order

1. Run `alembic upgrade head` as its own step with the new image.
2. Check it with `python -m homereach.persistence.schema_version` (exit code 0 means at head).
3. Roll out the API. In production it refuses to start if the schema is not at head, so a missed step shows up as a failed start, not as data errors.

Schema changes use expand, then migrate, then contract: a release must work with the schema before and after its own
migration, so the previous release keeps running while the new one rolls out and a rollback does not need a down-migration.

## Running the container

The image is built from `backend/Dockerfile` (context `backend/`). It holds the API and the migration scripts, runs as a
non-root user (uid 10001) and works with a read-only filesystem, so run it with `--read-only --tmpfs /tmp`, all capabilities
dropped and `no-new-privileges`. It has no test or lint tools: it installs from `backend/requirements-runtime.lock` with hashes.

```powershell
docker build -t homereach-api backend
# 1. migrate (same image, one-off)
docker run --rm -e HOMEREACH_DATABASE_URL=... homereach-api alembic upgrade head
# 2. check
docker run --rm -e HOMEREACH_DATABASE_URL=... homereach-api python -m homereach.persistence.schema_version
# 3. serve (settings per the tables above; production refuses unsafe ones)
docker run -d --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges -p 8000:8000 -e HOMEREACH_ENV=production ... homereach-api
```

- One process per container; scale with replicas. Rate limits are per instance until OPS-4.
- Probes: liveness `/healthz`, readiness `/readyz`. The image's built-in health check uses `/healthz` only.
- The signed model and evaluation report are **not** in the image (the committed model is development-signed and production
  refuses it). To enable scoring, supply a production-signed artifact and set `HOMEREACH_REGISTRY_DIR` and
  `HOMEREACH_EVALUATION_REPORT` to mounted paths.
- The base image is pinned by digest. Dependabot proposes updates; CI builds the image, runs `scripts/container-smoke.ps1`
  (needs Docker, also runnable locally) and scans it with Trivy.
- Not yet covered: image signing and provenance, and where images are published. That needs the hosting decision (H2.1).
