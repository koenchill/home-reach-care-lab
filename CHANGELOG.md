# Changelog

All notable changes, newest first. Format after [Keep a Changelog](https://keepachangelog.com/). Nothing has been tagged yet, so
everything is under **Unreleased**; the first tag is the repository owner's decision (see `docs/governance/releases.md`).

**No version of this system is approved for real patients.** Every entry is software behaviour against synthetic data. What is still
open, and who has to decide it, is in `docs/roadmap.md` and `docs/human-gates.md`.

Each entry names the roadmap item and the pull request. A change that needs a migration, a configuration change or a rollback
precaution says so.

## [Unreleased]

### Added
- Decision paper `docs/adr/0008-audit-chain-throughput.md` (proposed, for the security lead): why the single audit chain caps audited requests per second, why **adding API instances does not raise the cap**, the options with what each changes in what the chain proves, and a recommendation (leave as is, with a trigger for revisiting). On one laptop the ceiling for referral and slot reads was about 70 per second with one process (it was about 30 before the scheduler fix); a prototype that appends just before the commit carried about 100 with one process and about 140 with two. Exploratory, not capacity figures. **No code, behaviour, migration or configuration changes** (OPS-10).
- Synthetic volume for load tests: `python -m homereach.loadseed` adds thousands of fictional referrals and clinicians (refuses a tenant holding real-source referrals, refuses production settings without `--staging`, same seed gives same rows), and admission control: at most half the connection pool's worth of requests are worked on at once, the rest wait up to two seconds and are then refused with `503 server_busy` and `Retry-After`. New settings `HOMEREACH_DB_POOL_SIZE`, `HOMEREACH_DB_MAX_OVERFLOW`, `HOMEREACH_DB_POOL_TIMEOUT_SECONDS`, `HOMEREACH_MAX_INFLIGHT`, `HOMEREACH_ADMISSION_WAIT_SECONDS` (OPS-10, #78). The pool defaults are larger than SQLAlchemy's (10 plus 20 overflow, was 5 plus 10): check the database's `max_connections` before running several instances.
- Preparation for the first real sign-in (ID-1, H2.1): `scripts/check_oidc_provider.py` reads an identity provider's discovery document (https, no redirects, size and time limits) and reports what the application needs, what it can't use, and what only a real sign-in can show; `docs/runbooks/staging-signin-drill.md` is the step-by-step drill for sign-in, renewal, cap, refusal and sign-out. No application behaviour changes and nothing has been run against a real provider (#76).
- Quiet session renewal with a refresh token kept in memory only: renews a minute before the access token ends, follows rotation, stops on refusal, retries a lost connection, and is capped by the new build setting `VITE_OIDC_MAX_SESSION_MINUTES` (default 480). Needs the provider to issue refresh tokens (usually scope `offline_access`); otherwise nothing changes and the warning strip below applies (ID-1, #75).
- Warning strip before the session ends (from five minutes ahead, an alert in the last minute): how many unsent offline events will be lost, and a "Sign in again now" button only when none are waiting. Nothing renews a session (ID-1, INT-7, #74).
- Backup and restore rehearsal run in CI (`scripts/restore-drill.ps1`): dump, restore into a new PostgreSQL, audit chain, row-level security and recovery-epoch checks. It is not the staging drill and gives no RPO or RTO (OPS-9, #73).
- Two administrators to restore a suspended person: one asks, a different one approves; requests expire after 7 days (ID-4, #72). **Migration 0010.**
- Strip on every page for people allowed to read lone-worker alerts, with open and unacknowledged counts and a stale-list warning (OPS-5, #71).
- Supervisor screen for lone-worker alerts (`#/safety`): acknowledge, record one of three outcomes, stale-list and offline warnings (OPS-5, #69).
- Durable lone-worker (missed check-out) alerts, acknowledge and close endpoints, `homereach_safety_alerts_overdue` and the `MissedCheckoutUnacknowledged` rule (OPS-5, #68). **Migration 0009.**
- Session-only offline visit queue (`#/visits`) and `GET /api/v1/offline/schedule`; nothing is stored in the browser (INT-7, #67).
- Load and soak test harness for the read endpoints (`scripts/load_test.py`); no result yet (OPS-10, #66).
- `python -m homereach.retention` command for the retention purge: dry run by default (OPS-6, #65).
- Access review and emergency access screens (ID-4, #63).
- Detection of a database whose recovery epoch is behind the deployment's (an unfenced restore): `/readyz`, metric, `RecoveryEpochBehind` alert (OPS-9, #57).
- Rate limits shared across API instances through the database (OPS-4, #55). **Migration 0008.**
- Browser sign-in with authorization code and PKCE (ID-1, #54).
- Tenant-admin lifecycle, local suspension, break-glass with audit and review, access review report (ID-4, #52). **Migration 0007.**
- Metrics endpoint, SLI measurements, JSON logs, alert rules and runbooks (OPS-5, #51).
- Rotation drill against the built image and PostgreSQL; audit-chain head anchoring; public-key job claims and key rings (ID-2, ID-3, #42, #44, #45, #47, #48). **Migration 0006** (audit key id).
- OIDC token validation against a mock provider (ID-1, #41); shared feature library for training and serving (INT-4, #43); public-key model signing by the release pipeline (GOV-7 mechanism, #46).
- API container image with smoke test and vulnerability scan; production configuration refusals; schema-at-head startup check; `/readyz` (OPS-1, OPS-2, OPS-3, OPS-7, #36, #37).
- Retention purge job and legal holds (#23, **migration 0005**); recovery epoch stored in the database (#20, **migration 0004**).

### Changed
- **The access review report no longer scans the whole audit chain to find a grant's uses.** New index `audit_event (tenant, kind, actor)`. On PostgreSQL with 1,000,000 generated records the query went from about 79 ms (sequential scan) to about 4 ms (index scan); one query shape on one laptop, not a capacity result (`docs/load-testing.md`). **Migration 0011.** On PostgreSQL it is built with `CREATE INDEX CONCURRENTLY`, so audit appends are not blocked, but on a large chain it takes longer and uses I/O: run it off-peak. A cancelled build leaves an invalid index; running the migration again drops it and rebuilds. The previous release works against the new schema and simply doesn't use the index; no rollback precaution, no configuration (OPS-10).
- **Legal holds, identity reviews and a patient's disclosures are paged.** Each of `GET /legal-holds`, `GET /identity-reviews` and `GET /patients/{patient_ref}/disclosures` now takes `cursor` and `limit` (default 100, at most 500, otherwise `422`) and returns an added `next_cursor` (`null` on the last page); an unknown cursor, or one from another tenant or patient, is `422`. **Anything that read a whole list from one call must follow `next_cursor`; a disclosure list is complete only when `next_cursor` is null.** The downtime export and the offline schedule stay complete by design (`docs/governance/api-lifecycle.md`). Also corrected stale text in the roadmap (six required checks, the Workstream A summary). No migration, no configuration (OPS-10).
- **Reading slots and booking no longer ask the database once per clinician, pool and appointment.** One query now loads the in-flight appointments (with their referrals' place and equipment) for the clinician and pool builders to share, and booking builds only the clinician it is booking. A slots read takes 8 statements and a booking 30, whatever the roster; a booking with 60 extra clinicians took 95 statements before. Same results (checked against the old code on randomised data). On PostgreSQL with 500 clinicians a slots read went from about 910 ms to about 90 ms; with 40, from 110 ms to 47 ms (exploratory, one laptop, no appointments in the data; see `docs/load-testing.md`). One deliberate difference: an appointment whose referral belongs to another tenant is treated as having an unknown place. No migration, no configuration (OPS-10).
- **Audit chain verification reads the chain in batches of 5,000 records** instead of loading every record to check it. The result is the same (the first bad record, the same checkpoint; a tampered or deleted record at the edge of a batch is still found, and so is a return to an older key), and the memory needed no longer grows with the chain: on a chain of 100,000 records peak memory fell from 138 MB to 13 MB. The time to verify still grows with the chain, and the six-hourly full pass still runs inside the metrics scrape that is due (see `docs/observability.md`). Affects the metrics endpoint, `homereach.audit.anchor publish` and anything calling `SqlAuditSink.verify`; no migration, no configuration, rolling back restores the old memory behaviour (OPS-5).
- **`GET /api/v1/workspace` is paged.** The response keeps `summary` (now computed over the whole open queue in SQL), `queue`, `queue_order` and `as_of`, and gains `page` (`limit`, `returned`, `total_open`, `next_cursor`). `queue` holds at most one page: 50 rows by default, never more than 200 (`HOMEREACH_WORKSPACE_PAGE_SIZE`, `HOMEREACH_WORKSPACE_PAGE_MAX`; production start-up checks them); `?cursor=<next_cursor>&limit=<n>` fetches the next page, and an unknown cursor is `422`. **Anything that read the whole queue from one call now sees only the first page and must follow `next_cursor`.** The screen shows "Showing the first N of M" with a "Show more referrals" button. `GET /referrals` uses the same cursor. The defaults are for a human administrator to confirm. On PostgreSQL with 2,000 open referrals a first page is about 32 KB (was 668 KB) and the read held p95 71 ms at 10 requests per second on one laptop; an exploratory figure, not a capacity result (`docs/load-testing.md`). No migration; rolling back restores the full-queue response (OPS-10, #81).
- **Concurrent requests no longer fail with `409 version_conflict` on PostgreSQL.** Audit records are now appended under a transaction-level advisory lock (waiting at most three seconds, then `503`), where two requests used to take the same sequence number and one was refused, even for a read. Found by the load harness; the PostgreSQL tests now run concurrent requests. Rolling back past this restores the 409s under concurrency and changes no data (OPS-10, #78).
- The load harness reopens, once, a connection the server closed while it was idle instead of counting it as an error (OPS-10, #78).
- **`POST /api/v1/access/subjects/{subject}/restore` no longer restores.** It records a request; `.../restore/approve` by a different administrator restores, and `.../restore/cancel` withdraws it (ID-4, #72). Anything that called `restore` expecting an immediate effect must also call `approve` as a second person.
- User-visible product name is now **Apt Referral Platform**. Package names, environment variables (`HOMEREACH_*`), image and database names, metric and alert names are unchanged on purpose (#58, #60).
- Breaking-change check on the OpenAPI contract and a wallet-text guard run on every pull request (#19).

### Security
- Branch protection on `main` and `dev`, pinned and hash-locked dependencies, SBOMs, Dependabot, `SECURITY.md` (OPS-11 in part, #26, #32, #35).

### Foundation (earlier work, summarised)
- Domain core, authorization matrix, audit chain and observability (#3); persistence, tenant-scoped API and Alembic with row-level security (#6, **migration 0001**); read-only integration, identity review and reconciliation workers (#7, **migration 0002**); reproducible synthetic experiment and signed model artifact (#8); pilot scoring service with monitoring and randomized holdouts (#11, **migration 0003**); frontend workspace (#13); care-gap rules, degraded modes, rollout gates (#14); runbooks and governance documents (#16).

## Rollback notes

Roll back by redeploying the previous image. Down-migrations are not used (`docs/configuration.md`, "Deploy order"). Rolling back
**past** these entries has consequences you must handle first; the full table is in `docs/governance/releases.md`:

- Past **#68** (migration 0009): missed check-outs are no longer recorded or counted. Tell the on-call supervisor, who must then watch visits by other means.
- Past **#52** (migration 0007): local suspensions and break-glass are no longer enforced, so a suspended person can sign in again. Disable them in the identity provider first.
- Past **#72** (migration 0010): one administrator can restore a suspended person alone again, and a waiting restoration request is ignored. Tell the administrators.
- Past **#55** (migration 0008): rate limits go back to per instance.
