# Apt Referral Platform phased implementation plan

Derived from `home-reach-care-lab.docx` (revised Oct 18, 2026) and the Section 5 flowchart. Writes to any
source system stay off until the Phase 4 gate; everything earlier is shadow mode (doc §3).

Legend: **[code]** delivered by this repository, **[human]** needs an accountable person (see `human-gates.md`),
**[infra]** needs real cloud/partner environments that this repository only scaffolds.

## Phase 0 - Problem and data (decisions)
- Metric definitions with denominators and windows (doc §1): `docs/metrics.md`, executable in `homereach.metrics`. [code]
- Decision charter, owners, payer mix, EVV applicability, minors/proxies, partner, permissions. [human]
- Label definition (patient no-show / patient-initiated cancellation only), decision owner per task: `docs/decision-charter.md`. [code+human]
- Draft state-transition matrix, source-of-truth map, authorization matrix (executable in Phase 2). [code]
- Legal review (BAA, 42 CFR Part 2, information blocking, FDA CDS Jan 2026), ethics determination path. [human]
- Locale decision, RPO/RTO acceptance, sizing assumptions. [human]
- Exit: approved intended use, data permissions, one quarter of baseline metrics. [human]

## Phase 1 - Synthetic prototype closeout
- Label redefinition, generator disclosure, calibration slope/intercept + reliability bins, Brier skill, decision curve, operating point. [code: `app/science/`]
- Selection rule resolved: select on average precision at support capacity; Brier reported as secondary (ADR-0002). [code]
- API: idempotency retention, original-result replay, owner-only reset, 429 + Retry-After, pilot-only prediction flag, upload/raw-note blocking, synthetic banner. [code: `backend/`]
- Copy correction (no wallet/blockchain), graphic/flow corrections reflected in `docs/architecture.md`. [code]
- Live prototype check (#31). [human]

## Phase 2 - Enterprise foundation
- FastAPI + SQLAlchemy + Alembic; PostgreSQL tenant constraints, row-level security, exclusion constraints. [code]
- Executable authorization matrix (allow/deny by default) with negative tests. [code]
- State-transition contract v1 with stable problem codes. [code]
- Transactional outbox, inbox, evidence store interface (versioned, hashed), CDC-shaped change feed. [code]
- Tamper-evident audit chain, correlation/causation IDs, redacting telemetry. [code]
- CI/CD: tests, OpenAPI schema diff, SBOM, secret scan, signed artifact digest verification. [code]
- API lifecycle policy, retention schedule, breach runbook, patient-rights, subprocessor register. [code docs + human]
- No-store headers, session rules, i18n externalization, WCAG CI. [code]
- Restore drill, real IdP/OIDC, cloud IaC. [infra/human]

## Phase 3 - Read-only integration
- Scoped source adapter (HL7 v2 / FHIR-shaped, per partner), append-only inbound events, monotonic precedence, quarantine, cursor-after-persistence. [code]
- Patient identity matching review queue (never auto-merge). [code]
- Eligibility/verification expiry and SLA timers; readiness lifecycle. [code]
- Counts reconciliation report; baseline metric computation. [code]
- Real partner connection and sign-off. [infra/human]

## Phase 4 - Operational baseline
- Feasible-slot enumeration, booking transaction with lease, shared resources (interpreter/equipment), credentials, DST. [code]
- Visit state machine incl. `unresolved` reconciliation exception and amendment events. [code]
- Outreach rules (consent, quiet hours, max attempts, suppressions) and closed-loop notification facts. [code]
- Offline sync (whitelist, lease, per-item conflicts), safety check-in with escalation, EVV link, downtime export. [code]
- Clinical-review protocol and representative authority. [code]
- Real scheduler writeback, EVV aggregator, accepted clinical workflow. [infra/human]

## Phase 5 - Real evaluation
- Point-in-time dataset builder, patient-first then temporal split, leakage and maturity checks. [code]
- Subgroup/proxy analysis, decision curve, model card, registry with signed artifacts, independent approval record. [code]
- Scoring service (`/internal/v1/predictions`), score-instance lifecycle and invalidation. [code]
- Care-gap closure (measure rules), capacity forecasting baseline, extraction evaluation harness. [code]
- Real labels and independent deployment recommendation. [human]

## Phase 6 - Shadow and experiment
- Shadow scoring through the API with display logging; intervention log; randomized holdout assignment; power calculation tool; arm definitions. [code]
- Ethics determination, statistician sign-off, live pilot. [human]

## Phase 7 - Controlled production
- Drift/monitoring thresholds with named responders, feature-flag/model rollback, degraded modes, staged-rollout gates. [code]
- Load, failure injection, pen test, incident exercise, acceptance. [infra/human]

## Non-goals (carried through every phase)
No blockchain; no autonomous diagnosis, triage, treatment recommendation or denial of care; no model-set urgency;
no Redis/Kafka/Kubernetes without measured need; no unreviewed machine translation of clinical/legal text.
