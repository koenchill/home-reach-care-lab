# Traceability

Status values: **Done** (code + tests in this repo), **Scaffold** (code/docs exist, real environment or approval still needed, see `human-gates.md`),
**Human** (decision/approval only), **Planned** (not yet delivered). Updated by each PR.

## Flowchart nodes and edges

| Node / edge | Phase | Where | Status |
| --- | --- | --- | --- |
| Staff, Identity -> UI, Identity -> API | 2 | `homereach.policy`, `homereach.api.deps` (OIDC claims port) | Planned |
| UI | 1-4 | `frontend/` | Planned |
| API (versioned) | 1-2 | `homereach.api` | Planned |
| Rules | 4 | `homereach.domain.*` | Planned |
| DB (transactions) | 2 | `homereach.persistence` | Planned |
| Outbox and durable jobs | 2-3 | `homereach.persistence.outbox`, `homereach.integration.worker` | Planned |
| EHR -> Adapter -> Outbox | 3 | `homereach.integration.adapter` | Planned |
| Worker -> EHR, Worker -> Store | 4 | `homereach.integration.worker`, `homereach.integration.evidence` | Planned |
| DB -> CDC -> Warehouse, Store -> Warehouse | 2/5 | `homereach.persistence.cdc`, `science/` dataset builder | Planned |
| Warehouse -> Science -> Evaluation -> Registry | 5 | `science/` | Planned |
| Registry -> Scoring, API <-> Scoring | 5-6 | `homereach.scoring` | Planned |
| API/Worker -> Telemetry | 2 | `homereach.audit`, `homereach.observability` | Planned |

## Appendix A gaps (#1-45)

| # | Gap | Phase | Where | Status |
| --- | --- | --- | --- | --- |
| 1 | Metric numerators/denominators/windows | 0 | `docs/metrics.md`, `homereach.metrics` | Planned |
| 2 | Baseline before build | 0 | H0.4 | Human |
| 3 | Label conflates provider cancellations | 0/1/5 | `science` label module, tests | Planned |
| 4 | Selection on Brier; Brier skill | 1/5 | ADR-0002, `science` report | Planned |
| 5 | Equity attributes beyond language/region | 0/5 | `science` subgroup module, H0.5 | Planned |
| 6 | Experiment separates support vs. model; ethics; power | 6 | `homereach.experiment`, H6.1/H6.2 | Planned |
| 7 | Scores bypass API | 1/2/5 | `homereach.api.scores`, architecture doc | Planned |
| 8 | Breach, patient rights, protected data, info blocking, subprocessors | 0/2 | `docs/runbooks`, `docs/governance` | Planned |
| 9 | Payer/EVV applicability | 0 | H0.2, `homereach.domain.evv` | Planned |
| 10 | Safety check-in, downtime | 4 | `homereach.domain.safety`, downtime export | Planned |
| 11 | Offline clinician view | 4 | `homereach.domain.offline`, `frontend` | Planned |
| 12 | Expiry handling, DST | 2/4 | readiness, scheduling | Planned |
| 13 | Outreach consent/quiet hours | 4 | `homereach.domain.outreach` | Planned |
| 14 | Analytical store, shared features | 2/5 | `homereach.persistence.cdc`, `homereach.scoring.features` | Planned |
| 15 | Calibration slope, decision curve, operating point | 1/5 | `science` | Planned |
| 16 | Generator disclosure | 1 | `science` | Planned |
| 17 | Repeat patients, proxies, feedback loops | 5 | `science` | Planned |
| 18 | Model card, monitoring thresholds | 5/7 | `science`, `homereach.scoring.monitoring` | Planned |
| 19 | LLM gold set, OCR stage, pinning | 5 | `science` extraction harness | Planned |
| 20 | HL7 v2, X12, system auth | 3 | `homereach.integration` | Planned |
| 21 | Hosting no BAA; upload blocking | 1 | `homereach.api.guards` | Planned |
| 22 | RPO/RTO, degraded modes | 2/7 | `docs/runbooks`, `homereach.degraded` | Planned |
| 23 | Shared-device, MDM, WCAG | 2/4 | `frontend`, offline module | Planned |
| 24 | Identity matching, representatives, retention | 2/3/4 | integration, domain, `docs/governance/retention.md` | Planned |
| 25 | Claims/utilization/quality unused | 0/5 | care-gap measure rules | Planned |
| 26 | Minors/proxies | 0 | H0.2, representatives module | Planned |
| 27 | Single-revision conflicts | 2/4 | per clinician-day / referral locks | Planned |
| 28 | Idempotency retention, replay, reset, rate limits | 1 | `homereach.api` | Planned |
| 29 | Stray "wallet" text | 1 | verified absent; CI guard | Planned |
| 30 | Graphic corrections | 1 | `docs/architecture.md` | Planned |
| 31 | Live prototype review | 1 | H1.1 | Human |
| 32 | Authorization matrix + negative tests | 2 | `homereach.policy` | Planned |
| 33 | Cross-system state machine, source of truth, precedence | 0/2/3/4 | `homereach.domain.states`, `homereach.integration.precedence` | Planned |
| 34 | Proxy authority, clinical-review protocol | 4 | `homereach.domain.representatives`, `clinical_review` | Planned |
| 35 | Offline whitelist, lease, safe mode | 4 | `homereach.domain.offline` | Planned |
| 36 | Browser caches, local-data purge | 2/4 | no-store middleware, `frontend` | Planned |
| 37 | Score instance lifecycle | 5/6 | `homereach.scoring.lifecycle` | Planned |
| 38 | Shared-resource reservations | 4 | `homereach.domain.reservations` | Planned |
| 39 | Closed-loop notifications, lone-worker | 4 | `homereach.domain.notifications`, `safety` | Planned |
| 40 | Risk ranking vs. benefit | 5/6 | `science`, `homereach.experiment` | Planned |
| 41 | Recovery fencing | 2/7 | worker fencing, runbook | Planned |
| 42 | Audit integrity, correlation | 2 | `homereach.audit` | Planned |
| 43 | Artifact provenance | 2 | CI, `homereach.scoring.registry` signature | Planned |
| 44 | API breaking-change policy | 2/7 | `docs/governance/api-lifecycle.md`, schema-diff CI | Planned |
| 45 | Locales and translation governance | 0/2/4 | `frontend` i18n, `docs/governance/localization.md` | Planned |
