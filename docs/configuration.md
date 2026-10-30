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

## Keys (ID-2)

Every key that signs something (audit records, offline leases, job claims, model artifacts) lives in a **key ring**: one or more keys with ids, one of them active. New values are signed by the active key and carry its id, so a key can be rotated without invalidating what it already signed. Design and limits: `docs/adr/0005-key-management.md`. Procedure: `docs/runbooks/key-rotation.md`.

| Variable | Default | Rule |
| --- | --- | --- |
| `HOMEREACH_KEY_SOURCE` | `env` | `env` is one unnamed key per purpose, for development and tests. `files` reads key rings from `HOMEREACH_KEYS_DIR`. **Production requires `files`** |
| `HOMEREACH_KEYS_DIR` | none | Folder of mounted secrets, one sub-folder per purpose (`audit`, `lease`, `job`, and `artifact` when `HOMEREACH_ENABLE_PILOT_PREDICTION=1`). Each holds `keyring.json` (`{"active": "<id>", "keys": ["<id>", ...]}`, oldest first) and one `<id>.key` file per key (base64, at least 32 bytes decoded). In production the `job` and `artifact` rings must be Ed25519 with public keys only (`algorithm: ed25519`, `active: null`, `<id>.pub` files, no `.key`). The claim issuer holds the job private key (`python -m homereach.security.claims`); the release pipeline holds the model signing key (`python -m homereach.scoring.release`). Manage rings with `python -m homereach.security.keyring` |
| `HOMEREACH_KEY_RELOAD_SECONDS` | `5` | How often (files source) the key folder is checked for a rotation. A changed folder is loaded and checked as a whole; if it fails, the previous keys stay in use and `/readyz` shows `keys: stale` (the instance keeps serving). `0` turns reloading off, so keys are read only at startup |
| `HOMEREACH_AUTH_KEY` | `dev-only-auth-key` | Signs the **development** token port only. Not used when `HOMEREACH_IDENTITY=oidc` |
| `HOMEREACH_AUDIT_HMAC_KEY` | `dev-only-audit-key` | `env` source only: the audit key |
| `HOMEREACH_LEASE_KEY` | `dev-only-lease-key` | `env` source only: the offline lease key |
| `HOMEREACH_JOB_KEY` | `dev-only-job-key` | `env` source only: the job claim key |
| `HOMEREACH_REGISTRY_SIGNING_KEY` | development signing key | `env` source only: the model artifact key. Artifacts signed with the development key are refused in production |

In production, none of the four key variables above may be set at all (startup names the variable and refuses). Startup also
refuses a ring that cannot be read, a key shorter than 32 bytes, a key starting with `dev-only`, and any key used twice
(across purposes or ids). Rings are read at startup, so a rotation takes effect on restart.
## Identity (ID-1)

`HOMEREACH_IDENTITY=dev-token` (default) is the local HS256 port and is **refused in production**. `oidc` validates tokens from
the organisation's identity provider; design and limits are in `adr/0004-oidc-identity.md`. The settings below are checked at
startup in every environment when `oidc` is selected (a problem is named, values are never echoed).

| Variable | Default | Production rule / notes |
| --- | --- | --- |
| `HOMEREACH_IDENTITY` | `dev-token` | `dev-token` or `oidc`. Production requires `oidc` |
| `HOMEREACH_OIDC_ISSUER` | empty | Required. Must equal the token's `iss`. Production: https |
| `HOMEREACH_OIDC_AUDIENCE` | empty | Required. The token's `aud` must contain it |
| `HOMEREACH_OIDC_JWKS_URL` | empty | Required. Where the provider publishes signing keys. Production: https; never redirected |
| `HOMEREACH_OIDC_ROLE_MAP` | empty | Required once `oidc` is selected. JSON object `{"<provider app role>": "<internal role>"}`. Unmapped values grant nothing. Targets must be human roles (`system` is refused). The production map gives each internal role its own name (`domain/roles.py`, `standard_oidc_role_map`); the default stays empty so a forgotten map fails at startup |
| `HOMEREACH_OIDC_ALGORITHMS` | `RS256,ES256` | Comma-separated; only asymmetric algorithms (RS*, PS*, ES*) are accepted |
| `HOMEREACH_OIDC_TENANT_CLAIM` | `tenant` | Claim holding the tenant id (letters, digits, `.`, `_`, `-`; at most 63 characters) |
| `HOMEREACH_OIDC_ROLES_CLAIM` | `roles` | Claim holding the provider's groups or roles (a list, or a space-separated string) |
| `HOMEREACH_OIDC_REQUIRE_MFA` | `1` | `0` turns the MFA check off for local development. Production refuses `0` |
| `HOMEREACH_OIDC_MFA_AMR` | `mfa` | Comma-separated `amr` values that count as multi-factor. Check what your provider emits |
| `HOMEREACH_OIDC_LEEWAY_SECONDS` | `60` | Clock-skew allowance, 0 to 300 |
| `HOMEREACH_OIDC_MAX_TOKEN_LIFETIME_SECONDS` | `3600` | Rejects tokens whose `exp - iat` is longer (bounds how long a revoked session can keep working). 60 to 86400 |
| `HOMEREACH_OIDC_CLIENT_ID` | empty | The browser client's id (`VITE_OIDC_CLIENT_ID`). Empty, the default, means back-channel logout is off and `POST /api/v1/oidc/backchannel-logout` answers 404. When set, it must be the `aud` of the provider's logout token: one visible token, at most 200 characters. A session the provider ends is then refused on every API instance until the access token would have expired anyway |

## Browser sign-in (frontend build settings, ID-1)

The staff UI signs in with authorization code and PKCE as a public client (no client secret exists in a browser). These are
**build-time** settings (Vite reads them when the UI is built), not API environment variables. With none set, a development build
offers the paste-a-token box and a production build says sign-in is not set up. Partly set or malformed settings turn sign-in off
and show "set up incorrectly" on the sign-in page; the cause is named in the build or review, never on screen.

| Variable | Default | Notes |
| --- | --- | --- |
| `VITE_OIDC_AUTHORIZE_URL` | none | Required once any is set. `https`, or `http` only for localhost |
| `VITE_OIDC_TOKEN_URL` | none | Required. Same rule. The provider must allow this origin by CORS for the token request |
| `VITE_OIDC_CLIENT_ID` | none | Required. A public client registered at the provider with PKCE required and this redirect address |
| `VITE_OIDC_REDIRECT_URI` | the page origin plus `/` | Must be registered at the provider exactly |
| `VITE_OIDC_SCOPE` | `openid` | Must include `openid` |
| `VITE_OIDC_AUDIENCE` | none | Sent as `audience` if the provider needs it to issue a token for the API (must equal `HOMEREACH_OIDC_AUDIENCE`) |
| `VITE_OIDC_MAX_SESSION_MINUTES` | `480` | Whole number, 5 to 1440. The longest a person stays signed in by quiet renewal, counted from the interactive sign-in. Only matters when the provider issues a refresh token (usually: add `offline_access` to `VITE_OIDC_SCOPE`, and enable refresh token rotation at the provider). With no refresh token nothing is renewed and the session ends with the access token (`adr/0004-oidc-identity.md`) |
| `VITE_OIDC_LOGOUT_URL` | none | If set, sign-out also goes here (with `client_id` and `post_logout_redirect_uri`) to end the provider's session |
| `VITE_OIDC_REVOCATION_URL` | none | If set, sign-out posts the refresh token here (RFC 7009: `token`, `token_type_hint=refresh_token`, `client_id`; no secret) after telling this API to end the access token. The token is not put in the URL. A refusal or a wait past 3 seconds does not stop sign-out. With no refresh token, or with this unset, the refresh token is not revoked at the provider. The provider must allow this origin by CORS, the same as the token URL |

Back-channel logout is the provider calling the API, not the browser calling the provider, so it is not a `connect-src` entry. The address has to be reachable by the provider, which is hosting (H2.1). A logout that names a session (`sid`) ends that session only, and only if the access token also carries `sid`. A logout that names only the subject ends every session for that person. It needs `HOMEREACH_OIDC_CLIENT_ID`. Staff sign-out does not: the browser posts the access token to `POST /api/v1/session/end` (same origin as the rest of the API) and then drops it. That ends the token on every instance, and the provider session when the token carries `sid`. Quiet renewal posts `{"scope":"token"}` with the access token it is replacing, which ends that token only and leaves the session. A token with neither `jti` nor `sid` cannot be named and keeps working until it expires. The call waits at most 3 seconds, and a refusal does not stop sign-out. The development token is ended only on the process that received the call.

The built staff page carries a Content-Security-Policy (`frontend/src/auth/csp.ts`): scripts, styles and connections stay on this origin, and `connect-src` also allows the origins of `VITE_OIDC_TOKEN_URL` and `VITE_OIDC_REVOCATION_URL` when those are https, or http on localhost. The authorize and logout addresses are navigations, not connections, so they are not listed. A meta tag cannot set `frame-ancestors`; `vite preview` sends it as a header, and a real host has to as well (OPS-8). The development server does not apply the policy, because Vite's own client would violate it. The policy is fixed at build time. The same build also disables camera, microphone and location (`Permissions-Policy: geolocation=(), camera=(), microphone=()`, the same value the API sends). That meta tag is not honored by every browser, so `vite preview` and the development server send it as a header, and a real host should too.

The access token is kept in memory only. The one thing kept in `sessionStorage` is a single-use record (PKCE verifier, state,
nonce, return path) across the redirect to the provider: no token, no clinical or personal data. It is removed when the provider
sends the user back and expires after ten minutes. The built page's `connect-src` already includes those origins; a host that replaces the policy has to keep them.

## Request limits and browser access

| Variable | Default | Notes |
| --- | --- | --- |
| `HOMEREACH_ALLOWED_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated origins allowed to make state-changing requests. Same-host requests are always allowed. Set to an empty value for same-origin only. Production: each must be plain `https://host[:port]`, no wildcard, no path, no localhost |
| `HOMEREACH_MAX_BODY_BYTES` | `65536` | At least 1 |
| `HOMEREACH_MAX_STRING_CHARS` | `600` | At least 1 |
| `HOMEREACH_COMMAND_RATE_PER_MINUTE` | `30` | At least 1. Per user and bucket in any rolling minute; shared by every instance when the store is `database` |
| `HOMEREACH_PREDICTION_RATE_PER_MINUTE` | `20` | At least 1. Same |
| `HOMEREACH_RATE_LIMIT_STORE` | empty | `database` or `memory`. Empty means `database` on PostgreSQL and `memory` on SQLite. **Production requires `database`** (the counts are then shared across instances and survive restarts). `memory` is per process. `database` on a SQLite file is refused. Needs migration 0008; see `adr/0007-shared-rate-limiting.md` |
| `HOMEREACH_WORKSPACE_PAGE_SIZE` | `50` | Referrals on one page of the worklist (`GET /api/v1/workspace`) when the caller gives no `limit`. At least 1 and at most the maximum below. The summary and the open count always cover the whole queue, so a short page is never mistaken for a short queue. A product decision (`load-testing.md`) |
| `HOMEREACH_WORKSPACE_PAGE_MAX` | `200` | The most a caller may ask for with `limit`; larger requests are cut to this. At most 1000 |
| `HOMEREACH_AUDIT_FULL_PASS` | `scrape` | Where the periodic full verification pass over the audit chain runs. `scrape` (every 6 hours, inside the metrics scrape that is due: that scrape takes as long as the chain is long). `job`: the scrape never reads the chain from its start; it checks only the records after the position the scheduled job `python -m homereach.audit.fullpass run` last verified. With `job`, **nothing verifies the chain from the start unless that job runs**: no result, or one older than the maximum age below, makes the `audit_chain_integrity` SLI read as unmeasured (`SliUnmeasured`), never healthy. See `observability.md` and `runbooks/audit-integrity.md` |
| `HOMEREACH_AUDIT_FULL_PASS_MAX_AGE_HOURS` | `12` | Only with `job`: how old the job's last result may be before the integrity SLI reads as unmeasured. Set it above the job's interval (the documented interval is 6 hours). At least 1 |
| `HOMEREACH_DB_POOL_SIZE` | `10` | At least 1. Database connections kept open per API process (server databases only) |
| `HOMEREACH_DB_MAX_OVERFLOW` | `20` | At least 0. Extra connections allowed in a burst, on top of the pool. Remember the database's own limit: instances times (pool plus overflow) must stay under its `max_connections`, with room for the rate limiter's small pool and for workers |
| `HOMEREACH_DB_POOL_TIMEOUT_SECONDS` | `10` | At least 1. How long a request waits for a free connection before it fails |
| `HOMEREACH_MAX_INFLIGHT` | `0` | At least 0. Requests worked on at once per process; `0` means half of pool plus overflow (15 by default). Must not exceed half of pool plus overflow: a request that is denied needs a second connection while it holds the first, and requests that wait for a worker must not hold connections the running ones need. Extra requests wait (below) and are then refused |
| `HOMEREACH_ADMISSION_WAIT_SECONDS` | `2` | At least 0. How long a request waits for a place before it is refused with `503 server_busy` (and `Retry-After: 1`). `/healthz`, `/readyz` and `/metrics` are never held. A refused request counts against the availability objective. See `load-testing.md`, "What the first measurements found" |
| `HOMEREACH_IDEMPOTENCY_TTL_HOURS` | `48` | At least 1 |

## Data lifecycle and recovery

| Variable | Default | Notes |
| --- | --- | --- |
| `HOMEREACH_RETENTION_DAYS` | `{"closed_referral":2192,"idempotency_receipt":30,"outbox_event":90}` | JSON object of days per record class. Unset uses this working rule (`governance/owner-decisions.md`). An empty value configures nothing, and the purge then refuses to execute. An unlisted class is never purged. A `closed_referral` value above 2192 is refused while H0.2 is open |
| `HOMEREACH_RECOVERY_EPOCH` | `0` | A floor, never the source of truth (that is in the database). Raise it after restoring a backup; see `runbooks/backup-restore.md`. A database whose stored epoch is below it is reported as `behind` (readiness, metric, alert, startup log) until the epoch is advanced |
| `HOMEREACH_EPOCH_SEEN_FILE` | empty | Absolute path of a file, outside the database backup, that records the highest epoch this deployment has used. The file only rises. Empty is allowed in local development (detection then depends on process memory and the floor). Production requires it, and the directory must already exist. A restart with this file set still reports `behind` after an older database is restored |
| `HOMEREACH_SCHEDULER` | `off` | `off` or `on`. `python -m homereach.scheduler` runs one tick and exits when this is `on`. `off` prints that it is off and does not open the database. This process does not sign claims, does not loop, and does not execute a purge. It is not a hosted scheduler |
| `HOMEREACH_SCHEDULER_CLAIMS` | empty | Directory of claim files, one signed claim per file, used only when the scheduler is `on`. The issuer writes them. Two claims for the same command, or claims for two tenants, are refused. Empty or missing when the scheduler is `on` is a misuse |

## Scoring

| Variable | Default | Notes |
| --- | --- | --- |
| `HOMEREACH_ENABLE_PILOT_PREDICTION` | `0` | `1` loads the signed model at startup; a model that fails verification stops the process |
| `HOMEREACH_SCORE_DISPLAY_MODE` | `shadow` | `shadow` or `display`. Production refuses `display` while H0.6 is unsigned. The service cannot record that signature |
| `HOMEREACH_REGISTRY_DIR` | `science/artifacts/registry` | Folder with the signed model artifact |
| `HOMEREACH_EVALUATION_REPORT` | `docs/evaluation/report.json` | Evaluation report served with the model |

## Health endpoints

| Path | Use | Answers |
| --- | --- | --- |
| `/healthz` | Liveness probe | `200` while the process runs. Never touches the database, so a database outage does not restart healthy processes |
| `/readyz` | Readiness probe | `200` only when the database answers, the schema is at the Alembic head, the recovery epoch is readable (a database behind the floor still answers `200`, with `recovery_epoch: behind`) and (if enabled) the model is loaded. Otherwise `503` with ok/fail per check and no detail |

## Metrics, logs and alerts (OPS-5)

| Variable | Default | Notes |
| --- | --- | --- |
| `HOMEREACH_METRICS_TOKEN` | empty | Turns on `GET /metrics` (Prometheus text format). Empty means the endpoint answers `404`. Scrapers send `Authorization: Bearer <token>`. Production: at least 32 characters, not a `dev-only` value. Keep the endpoint on the internal network as well; the token is a second lock, not the first |
| `HOMEREACH_LOG_FORMAT` | empty | `json` (one redacted object per line) or `text`. Empty means `json` in production and `text` elsewhere |

What is exported, what each SLI maps to, what is **not** measured yet, and how the alerts are built: `docs/observability.md`.
Alert rules: `ops/alerts.yml`. Each alert links the runbook in `docs/runbooks/`.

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
docker build --build-context features=libs/features -t homereach-api backend
# 1. migrate (same image, one-off)
docker run --rm -e HOMEREACH_DATABASE_URL=... homereach-api alembic upgrade head
# 2. check
docker run --rm -e HOMEREACH_DATABASE_URL=... homereach-api python -m homereach.persistence.schema_version
# 3. serve (settings per the tables above; production refuses unsafe ones). Key rings are mounted read-only, never passed as variables:
docker run -d --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges -p 8000:8000 -v /path/to/keys:/run/homereach/keys:ro -v /var/lib/homereach:/var/lib/homereach -e HOMEREACH_KEY_SOURCE=files -e HOMEREACH_KEYS_DIR=/run/homereach/keys -e HOMEREACH_EPOCH_SEEN_FILE=/var/lib/homereach/epoch-seen -e HOMEREACH_ENV=production ... homereach-api
```

- The epoch file is on its own writable volume, outside the database backup. Do not put it on the `/tmp` tmpfs: that disk disappears when the container is replaced, and a restart would no longer notice an older restored epoch. The directory must exist and be writable by uid 10001 before the process starts. The image smoke test uses `/tmp/homereach-epoch-seen` only because that throwaway container already has a tmpfs on `/tmp`.
- One process per container; scale with replicas. Rate limits are shared through the database (`HOMEREACH_RATE_LIMIT_STORE`), so replicas share one budget per user.
- Probes: liveness `/healthz`, readiness `/readyz`. The image's built-in health check uses `/healthz` only.
- The signed model and evaluation report are **not** in the image (the committed model is development-signed and production
  refuses it). To enable scoring, supply a production-signed artifact and set `HOMEREACH_REGISTRY_DIR` and
  `HOMEREACH_EVALUATION_REPORT` to mounted paths.
- The base image is pinned by digest. Dependabot proposes updates; CI builds the image, runs `scripts/container-smoke.ps1`
  (needs Docker, also runnable locally) and scans it with Trivy.
- Not yet covered: image signing and provenance, and where images are published. That needs the hosting decision (H2.1).
