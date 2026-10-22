# Roadmap to production (backlog for later execution)

This file turns the production-readiness review into three workstreams. It is a backlog, not a promise: **nothing here makes
the system approved for real patients.** Gates stay Open in `human-gates.md` until a named person signs.

How to read it:

- **Type**: `Code` (can be done and tested here with synthetic data), `Decision` (needs a choice before code), `Human` (only an
  accountable person or a real external environment can complete it).
- **Needs**: the gate or item that must exist first. Items with no `Needs` can start now.
- **Done when**: the evidence that closes the item. Each closed item should also update `traceability.md`.

CI and engineering hygiene (lockfiles, vulnerability scan, SBOMs, pinned actions, Dependabot, CODEOWNERS, SECURITY.md, PR template)
is finished and not repeated here. Branch protection is applied; the rest of OPS-11 is still open.

## Sequencing

The long poles are people and contracts, not code. Start the human items in Workstream C **in parallel** with the code items,
because most later code is blocked on them.

| Wave | Goal | Items |
| --- | --- | --- |
| 0. Start now (no dependencies) | Remove avoidable risk and unblock others | OPS-1, OPS-2, OPS-3, OPS-7, OPS-11, ID-1 (against a mock IdP), ID-2 design, INT-4, GOV-1 to GOV-4 kicked off |
| 1. After hosting and identity provider are chosen (H2.1) | Run somewhere real, safely | OPS-4, OPS-5, OPS-8, OPS-9, ID-1 live, ID-2, ID-3 |
| 2. After a source partner and agreements (H0.3, H3.1) | Real data path | INT-1 to INT-3, INT-5, INT-6, OPS-6, OPS-10 |
| 3. After the clinical workflow is accepted (H4.1) and the model is approved (H5.1) | Clinician-facing use | INT-7, INT-8, GOV-6 to GOV-9, OPS-12 |

---

## Workstream A: Deployability and operations

Today: the only container artefact is the local dev compose file. There is no Dockerfile, no infrastructure code and no hosting.
Migrations run through Alembic but nothing runs them at deploy. `/healthz` exists; there is no readiness check or metrics endpoint.
The rate limiter is in memory per instance, and `allowed_origins` is hard-coded to localhost.

| ID | Item | Type | Needs | Done when |
| --- | --- | --- | --- | --- |
| OPS-1 | **Done** (`backend/Dockerfile`, `scripts/container-smoke.ps1`, CI job `container`; see `configuration.md`). API container image: non-root user, base image pinned by digest, installs from `requirements.lock` with `--require-hashes`, no dev extras, health check. Add image vulnerability scan and the Docker ecosystem to Dependabot | Code | | Image builds in CI, scan runs, image starts and passes `/healthz` in a CI smoke test |
| OPS-2 | **Done** (API refuses to start in production unless the schema is at the Alembic head; python -m homereach.persistence.schema_version for pipelines; deploy order in configuration.md). Migration step as a separate deploy job (`alembic upgrade head`), and the API refuses to start if the database revision is not head. Write the expand/contract rule for schema changes | Code | | Test: API against an out-of-date schema refuses to serve; doc in `docs/governance/api-lifecycle.md` |
| OPS-3 | **Done** (/readyz). Split liveness (`/healthz`) from readiness (`/readyz`): database reachable, migration at head, model artifact loads, recovery epoch readable | Code | | Tests for each failing dependency return 503 without leaking details |
| OPS-4 | **Built and tested.** Decision: the database (`adr/0007-shared-rate-limiting.md`). Sliding-window counts per user, bucket and minute in `rate_window` (migration 0008, row-level security), one atomic conditional update, counted even when the request fails, own small connection pool, fails closed with 503, computed Retry-After; `HOMEREACH_RATE_LIMIT_STORE` (production requires `database`). Two API instances over PostgreSQL share one budget, and 80 racing checks let exactly the limit through. **Still open:** requests that never authenticate are not limited here (edge, OPS-8); cost at load unmeasured (OPS-10); SQLite files keep the per-process limiter. Shared rate limiting (database or cache) so limits hold across instances and restarts | Decision, then Code | Choose store | Two-instance test shows one shared budget |
| OPS-5 | **Built and tested; wiring still open.** Token-gated `/metrics`; every catalogued SLI has an exported metric or a stated gap (`homereach_sli_measured` shows which); request and latency metrics by route template; queue, reconciliation, source-age, abstention, drift and audit-chain gauges (read per tenant under row-level security, tested as a plain role on PostgreSQL); JSON logs with request id and redaction; `ops/alerts.yml` linked to six new runbooks; see `observability.md`. **Still open:** `missed_checkout_alerts` cannot be measured (safety alerts are not stored); no distributed tracing (needs a collector, H2.1); Prometheus, the alert manager, paging and the on-call rota are not set up (H2.1, H0.8). Metrics and tracing: expose the SLIs already catalogued in `observability`, JSON logs with request id and redaction, alerts tied to the runbooks | Code | OPS-3 | Every SLI has an exported metric, a threshold and a runbook link (existing test extended) |
| OPS-6 | **Command built and tested; scheduling open.** `python -m homereach.retention` runs `job.purge` for one tenant under one signed claim: dry run by default, `--execute` only with `--approval-ref`, refused with no period configured, claim and recovery-epoch checks, legal holds win, counts to the audit chain and stdout (`runbooks/retention-purge.md`). **Still open:** the periods (H0.2, H0.3), a scheduler and claim supply on the hosting platform (H2.1), alerting on a failed run, and the staging dry run. Scheduler for `job.purge`: dry run by default, execute only with an `approval_ref`, report counts to the audit chain | Code, then Human | H0.2 and H0.3 (retention periods set by compliance) | Scheduled dry run in staging; first real execution approved in writing |
| OPS-7 | **Done** (see configuration.md; the doc is checked against the code by a test). Production configuration: `allowed_origins`, body limits and rate limits from environment; production refuses SQLite, localhost origins and missing keys; one settings reference table in the docs | Code | | Startup tests for each refusal; reference doc generated or checked in CI |
| OPS-8 | Infrastructure as code for staging and production: network, TLS, secrets, WAF, logging, private database | Code | H2.1 (hosting and BAA) | `plan` reviewed; staging stands up from scratch from the repo |
| OPS-9 | **Detection built; automation and drill open.** The older-epoch-after-restore case is now automatic: the database epoch is compared with the floor and with the highest epoch this process has seen, reported in `/readyz` (`behind`), the epoch endpoint, a metric, the `RecoveryEpochBehind` page and a startup log; advancing lands above the highest known epoch. Still open: backup and restore automation, the restore drill, and a durable (non-memory) record of the highest epoch used | Code, then Human | H0.8 (RPO/RTO), H2.1 | Drill meets RPO/RTO and is recorded (closes H2.2) |
| OPS-10 | **Harness built and tested; no result.** `scripts/load_test.py` (read endpoints, open loop so queueing shows as latency, warm-up excluded, per-window drift, errors per the availability SLI, an invalid verdict when refusals dominate, synthetic data only, remote hosts need a flag); see `load-testing.md`. **Still open:** the agreed load (H0.8), staging with the production shape (H2.1, OPS-8), a write mix, the actual runs and the capacity sizing. Load and soak tests, capacity sizing | Code | H0.8, OPS-1 | Report with p95 latency and error rate at the agreed load |
| OPS-11 | Release controls on the repository. **Done in part:** branch protection on `main` and `dev` (pull request required, five CI checks required, no force-push or deletion, administrators included), applied by `scripts/apply-repo-settings.ps1` and described in `governance/repo-settings.md`. **Still open:** private vulnerability reporting (not available while the repository is private; `SECURITY.md` says to contact the owner), a second reviewer so approvals can be required, and release tags with a changelog and rollback note | Human (repo owner) | | Raise approvals above 0 once a second reviewer exists; enable reporting when the repository is public; first tagged release |
| OPS-12 | Penetration test and incident exercise | Human | Staging (OPS-8) | Findings closed or accepted in writing (closes H7.1) |

## Workstream B: Identity and integrations

Today: the identity provider is an HS256 development token port. EHR, scheduler and evidence store are fakes. HL7 v2 and X12 are
not built. There is no change-data-capture pipeline. Training and serving share feature code (INT-4). The UI keeps nothing
offline although the server side of offline mode exists.

| ID | Item | Type | Needs | Done when |
| --- | --- | --- | --- | --- |
| ID-1 | **Built and tested against a mock provider** (`api/oidc.py`, `adr/0004-oidc-identity.md`, `tests/mock_idp.py`). **Browser sign-in built and tested against a fake token endpoint:** authorization code with PKCE, token in memory only, single-use credential-free record across the redirect, state and nonce checks, session ends with the token (see the ADR addendum and `configuration.md`). Still open: the live provider (H2.1), one real sign-in in staging, silent renewal, back-channel logout. Real OIDC identity: validate issuer, audience, signature (JWKS rotation), expiry and clock skew; map IdP claims to tenant and role; MFA by IdP policy; session revocation. Build first against a mock IdP in tests | Code | Live: H2.1 | Contract tests against the mock; one staging sign-in with a real IdP |
| ID-2 | **Built and tested, interim provider (mounted files).** Key ids on everything signed; key rings per purpose (HMAC and Ed25519); production refuses keys in the environment; **rotation without a restart** (reload with refusal rules, `/readyz` shows `keys: stale`); an executable provider contract (`tests/ring_contract.py`) that a managed key service must pass; **audit chain head anchoring** (signed anchors checked without the audit key; `homereach.audit.anchor`); a rotation drill against the built image and PostgreSQL (`scripts/rotation-drill.ps1`, runs in CI). **Still open (human or infrastructure):** choose and integrate the managed key service (H2.1); put the anchor store on storage the audit writers cannot modify; run the drill in staging. Key management: move auth, audit, lease, job and model-signing keys to a managed key service; key ids and rotation; remove key material from environment variables | Decision, then Code | H2.1 | Rotation drill passes in the target environment; no key in env or repo |
| ID-3 | **Claim split built:** the issuer holds an Ed25519 private key; the API and workers hold public keys only and production refuses anything else; `homereach.security.claims` issues, verifies and keeps a hash-chained issuance log; tests show holding the API's keys cannot forge a claim. **Still open:** per-worker identity (a claim is not bound to a particular worker; needs platform workload identity, H2.1) and a service in place of an operator with a shell, with the log shipped off the issuer. Workload identity for workers and jobs instead of one shared HMAC key; claim issuance audited | Code | ID-2 | A job claim cannot be forged by anyone holding only the API key |
| ID-4 | **Built and tested; process still open.** `tenant_admin` role; register of observed subjects (first and last seen, role changes audited); local suspend and restore, effective on the next request; break-glass limited to emergency-flagged actions (today, reading a referral or appointment), time-boxed, reason required, each use in the audit chain, reviewed by someone else within 72 hours; access review report with a digest, signed off by attestation; metric, alerts and runbook; see `governance/access-governance.md`. **Still open:** suspension does not reach the identity provider; no dual control between administrators; the screens (Access review, Emergency access) are built and tested but have had no usability review with the real reviewers; alerts need routing (H2.1); who the privacy officer and backup are (H0.8); the first real quarterly review. Access governance: tenant-admin lifecycle, time-boxed break-glass with mandatory audit and review, periodic access review report | Code | ID-1 | Break-glass appears in the audit chain and in a review report |
| INT-1 | Source partner and data permissions (agreements, BAAs, permitted fields) | Human | H0.3 | Signed agreement recorded; field list approved |
| INT-2 | First real source adapter behind the existing port (FHIR first), with contract tests against the partner's sandbox and source-owner sign-off on counts | Code, then Human | INT-1, H3.1 | Counts reconcile with the source owner's numbers |
| INT-3 | HL7 v2 and X12 parsers, only for the message types the partner actually sends | Code | INT-1 (partner spec) | Parser tests from partner-supplied synthetic samples; unknown segments rejected, not guessed |
| INT-4 | **Shared library done** (`libs/features`, `adr/0006-shared-feature-library.md`, parity tests in `backend/tests/test_feature_parity.py` and `science/tests`). **Still open:** the CDC pipeline and analytical store, and its lag metric. Shared feature library used by both `science` and serving, with a parity test; then the CDC pipeline to the analytical store | Code | | Same inputs give identical features in both paths (test); CDC lag metric exists |
| INT-5 | Outbox delivery to real systems: retry policy, dead-letter queue, reconciliation of failures, scheduler/EVV write access | Code, then Human | INT-2, H4.2 | Failure drill shows no lost or double-sent events |
| INT-6 | Identity matching tuned on real data; review-queue sizing | Code | INT-2 | Match thresholds approved by the data steward |
| INT-7 | **First scope built and tested: session-only.** `#/visits` loads the clinician's visits under a lease (`GET /api/v1/offline/schedule`, six fields) and records check-in, check-out and short notes without a connection; events wait in memory and are sent when the device is back online (server answers per event; conflicts and rejections are kept for a person and never retried). Whitelists mirror `domain.offline`; cached visits go at lease end and everything goes on sign-out, expiry or a refused token; nothing is written to browser storage (lint-enforced); a warning shows on every page while events are unsent. **Deliberate limits:** closing or reloading the page loses unsent events (stated on screen); events unsent at lease end are kept until sent rather than dropped silently; a store that survives a reload, PIN or device binding and shared-device rules are not built (clinical lead, MDM policy); `referral_id` in the schedule is a proposed field needing privacy approval; assignment version is a constant 1 until reassignment exists; no usability test on real devices. Offline UI store: whitelisted fields only, lease and expiry from `domain.offline`, purge on sign-out and on lease end, shared-device rules from MDM | Code, then Human | H4.1 | Browser test proves nothing outside the whitelist is stored and purge works (in-memory version: unit and page tests); device test for any persistent version |
| INT-8 | Real extractor with a gold set, OCR stage and pinned model versions | Code, then Human | INT-1 | Gold-set accuracy and failure modes reported and accepted |

## Workstream C: Clinical, legal and model governance

Almost all of this is human work. The repo supplies templates and the code that consumes the decisions. Do not mark a gate
complete from code. Each item says what the repo does once the decision exists.

| ID | Item | Type | Gates | What unlocks in the repo |
| --- | --- | --- | --- | --- |
| GOV-1 | Decision charter, intended use, decision owners | Human | H0.1 | `docs/decision-charter.md` owners filled; owners named for monitoring thresholds and care-gap measures (currently `draft_needs_owner`) |
| GOV-2 | Payer mix, EVV applicability, minors and proxy scope | Human | H0.2 | `domain.evv` rules switched on or off; proxy scope in `domain.clinical_review`; input to retention periods |
| GOV-3 | Retention periods per record class, legal-hold procedure, privacy-officer role holder | Human | H0.2, H0.3 | Set `HOMEREACH_RETENTION_DAYS`; schedule the purge job (OPS-6) |
| GOV-4 | Hosting, subprocessors and BAAs; breach-response owner and legal deadlines | Human | H0.3, H2.1 | Fill `governance/subprocessors.md` and `runbooks/breach-response.md`; unblock OPS-8 |
| GOV-5 | Baseline metrics for one quarter; subgroup attributes approved | Human | H0.4, H0.5 | Baseline replaces synthetic reference in `docs/metrics.md`; subgroup list in the model card |
| GOV-6 | Regulatory review of intended use (FDA clinical decision support) | Human | H0.6 | Decides whether scores may ever be shown; keeps `score_display_mode` at `shadow` until answered |
| GOV-7 | Independent model review and approval; monitoring thresholds signed by an owner. **Signing mechanism built:** the release pipeline signs with an Ed25519 private key (`homereach.scoring.release`), serving verifies with public keys only, production refuses shared-secret signatures, the dev key and unapproved models. **The review and the approval record are human work and are not done**; production still refuses every model | Human | H5.1 | Required before `display` mode; artifact signed by the release key after the approval record exists |
| GOV-8 | Ethics determination (quality improvement vs. research) and power calculation | Human | H6.1, H6.2 | Experiment start gate accepts a real `approval_ref` |
| GOV-9 | Clinical workflow acceptance, downtime and lone-worker drills, clinical-review protocol content approval, locales and translation owner | Human | H4.1, H0.7 | Drill results attached to the runbooks; protocol text approved; locale list for the UI |
| GOV-10 | RPO/RTO and sizing acceptance; final acceptance review | Human | H0.8, H7.1 | Feeds OPS-9, OPS-10 and the release decision |

## What I would not do yet

- Do not set any retention period, enable `display` mode, or turn on real integrations before the gates above are signed.
- Do not treat the synthetic model's scores as clinically meaningful. It cannot pass its own rollout gates.
