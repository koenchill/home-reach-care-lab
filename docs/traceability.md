# Traceability

Status values:

- **Done**: code and tests exist in this repo and run in CI against synthetic data.
- **Scaffold**: code or documents exist, but a real environment, a real integration or a human approval is still needed
  (see `human-gates.md`), or part of the item is not yet built (stated in the note).
- **Human**: a decision or approval only; automation does not complete it.
- **Planned**: not yet delivered.

"Done" never means approved for real patients. Every gate in `human-gates.md` is still **Open**. Staff read that list on `#/human-gates`. The page does not sign a gate. Staff read the eight to start on `#/decisions`. That page does not perform one. Updated by each PR.

## Flowchart nodes and edges

| Node / edge | Phase | Where | Status | Note |
| --- | --- | --- | --- | --- |
| Staff, Identity -> UI, Identity -> API | 2 | `homereach.policy`, `homereach.api.auth` | Done | OIDC token validation and browser sign-in (authorization code with PKCE) are tested against a mock provider (ADR-0004). The development token is refused in production. A live provider and a real sign-in are still H2.1 |
| UI | 1-4 | `frontend/` | Done | Workspace, referral detail, score panel, downtime, and session-only offline visits (`#/visits`). Nothing is written to browser storage. A store that survives a reload is not built. Live review is H1.1; clinical acceptance is H4.1 |
| API (versioned) | 1-2 | `homereach.api`, `docs/openapi.json` | Done | |
| Rules | 4 | `homereach.domain.*` | Done | Care-gap measures stay `draft_needs_owner`. A reconciliation owner records one outcome per appointment. Unknown stays open. A score cannot write it |
| DB (transactions) | 2 | `homereach.persistence`, `alembic` migrations | Done | Forced RLS verified in CI on Postgres |
| Outbox and durable jobs | 2-3 | `persistence.models.OutboxEvent`, `integration.jobs` | Done | |
| EHR -> Adapter -> Outbox | 3 | `integration.ports`, `mapping`, `ingest`, `fakes` | Done | FHIR-shaped adapter and a fake source are tested into the outbox. A live source is H3.1. HL7 v2 and X12 stay gap 20 until a partner supplies message types (INT-3) |
| Worker -> EHR, Worker -> Store | 4 | `integration.jobs`, `integration.evidence` | Done | Fake scheduler writeback is tested. The worker appends versioned hashed evidence in this database and that evidence is published to the analytical store. Real scheduler write access is H4.2 |
| DB -> CDC -> Warehouse, Store -> Warehouse | 2/5 | `integration.cdc`, `analytical_fact` | Done | Change feed and analytical store are tested on synthetic data, with a lag metric. Science reads that export, not the scheduling tables. A hosted warehouse and a real source are H2.1 and H3.1 |
| Warehouse -> Science -> Evaluation -> Registry | 5 | `app/science/`, `docs/evaluation/` | Done | Synthetic only; independent approval is H5.1 |
| Registry -> Scoring, API <-> Scoring | 5-6 | `homereach.scoring`, `api.scoring_routes`, ADR-0003 | Done | Shadow by default. The synthetic model cannot pass rollout gates, and display mode stays off until H5.1 |
| API/Worker -> Telemetry | 2 | `homereach.audit`, `homereach.observability` | Done | |

## Appendix A gaps (#1-45)

| # | Gap | Phase | Where | Status | Note |
| --- | --- | --- | --- | --- | --- |
| 1 | Metric numerators/denominators/windows | 0 | `docs/metrics.md`, `domain.metrics` | Done | |
| 2 | Baseline before build | 0 | H0.4 | Human | |
| 3 | Label conflates provider cancellations | 0/1/5 | `science` label and split modules, tests | Done | |
| 4 | Selection on Brier; Brier skill | 1/5 | ADR-0002, `science.registry`, report | Done | |
| 5 | Equity attributes beyond language/region | 0/5 | `homereach_features.equity_attributes`, H0.5 | Done | Language and region are the only reported attributes. Age band, sex, race/ethnicity, payer and rurality are proposed, unapproved, and not model inputs. H0.5 stays open |
| 6 | Experiment separates support vs. model; ethics; power | 6 | `scoring.experiment`, `science.experiment`, H6.1/H6.2 | Done | Holdout gets no intervention and no score. Power is calculated. A stored reference is not an ethics determination (`ethics_determined` stays false). Production refuses to start an experiment. H6.1 stays open |
| 7 | Scores bypass API | 1/2/5 | `api.scoring_routes`, `docs/architecture.md` | Done | Machine-only prediction path; one display route |
| 8 | Breach, patient rights, protected data, info blocking, subprocessors | 0/2 | `domain.rights`, `docs/runbooks/breach-response.md`, `docs/governance/subprocessors.md` | Scaffold | `domain.rights` is written and tested, and nothing in the service calls it, so a rights request cannot be opened there. No information-blocking exception is claimed. Vendors are selected and unsigned. The breach runbook is unapproved. H0.3 stays open |
| 9 | Payer/EVV applicability | 0 | H0.2, `domain.evv` | Scaffold | A check of the six elements is written and tested, and nothing in the service calls it. `submission_allowed` stays false because no state confirmation is recorded. H0.2 stays open |
| 10 | Safety check-in, downtime | 4 | `domain.safety`, downtime export, `runbooks/downtime.md`, `runbooks/lone-worker.md` | Done | A clinician who checked in is followed until check-out, also when the visit is disputed or changed at the source meanwhile. A missed check-out raises an alert with acknowledgement and an immutable disposition. Nobody is paged: someone has to be looking at the page. `drill_recorded` is false. H4.1 stays open |
| 11 | Offline clinician view | 4 | `domain.offline`, `frontend/src/offline`, `#/visits` | Done | Session-only. The clinician loads visits under a lease and queues check-in, check-out and a short note in memory. The server keeps a note it receives, and the referral page shows it. Sending an event twice is harmless. A reload or the end of the session drops unsent events. A store that survives a reload is not built (H4.1) |
| 12 | Expiry handling, DST | 2/4 | `domain.readiness`, `domain.scheduling`, `domain.timeutil` | Done | |
| 13 | Outreach consent/quiet hours | 4 | `domain.outreach` | Scaffold | The rules are written and tested, and the notice job does not call them. A notice is sent without checking consent, suppression or quiet hours. Only a fake delivery service exists, so nobody has been contacted. This has to be wired in before a real one is connected |
| 14 | Analytical store, shared features | 2/5 | `app/features`, `integration.cdc`, `science.warehouse` | Done | Shared feature library, parity test, change feed, analytical store and `homereach_cdc_lag_seconds` (ADR-0006). Misses and contacts are counted from exported facts. A hosted warehouse and a real source are H2.1 and H3.1 |
| 15 | Calibration slope, decision curve, operating point | 1/5 | `science.metrics` | Done | |
| 16 | Generator disclosure | 1 | `science.generate`, model card | Done | |
| 17 | Repeat patients, proxies, feedback loops | 5 | `science.splits`, `science.modelcard` | Done | Readiness fails when a patient id repeats across cohorts. A row with support before the label is named and kept out of a clean set. Suspected proxies stay pending review. A real-data review is still H0.5 |
| 18 | Model card, monitoring thresholds | 5/7 | `docs/evaluation/model_card.md`, `scoring.monitoring` | Done | Thresholds need owner sign-off |
| 19 | LLM gold set, OCR stage, pinning | 5 | `science.extraction` | Done | A pinned rules extractor reports on three fictional documents. `accepted` and `ocr_connected` stay false. A scanned document without a declared OCR stage and version is refused. No person has accepted the report |
| 20 | HL7 v2, X12, system auth | 3 | `homereach.integration` | Done | FHIR-shaped mapping is tested. HL7 v2 and X12 text is refused with no fields. `accept_partner` refuses every presented credential because none is configured. No dialect is built |
| 21 | Hosting no BAA; upload blocking | 1 | `api.guards`, `governance/subprocessors.md` | Done | No hosting chosen |
| 22 | RPO/RTO, degraded modes | 2/7 | `domain.degraded`, `docs/runbooks/`, `#/degraded` | Done | Every dependency has a catalog entry, including what must never happen. Targets are 1 hour and 4 hours and `met` is false. H0.8 and H2.2 stay open |
| 23 | Shared-device, MDM, WCAG | 2/4 | `domain.device`, `frontend` (axe tests, in-memory token), `api.guards` | Done | A session does not survive a reload, and a shared device is not supported. MDM is not enrolled. Axe checks the English screens in CI |
| 24 | Identity matching, representatives, retention | 2/3/4 | `integration.ingest`, `domain.clinical_review`, `governance/retention.md`, `retention.purge`, legal holds | Done | A person records link or distinct. `match_policy` has no approved automatic threshold. Linking two records moves patient legal holds and disclosure entries to the reference that is kept. The representative check is written and tested, and nothing calls it (gap 34). Working retention periods apply when the setting is unset, and the purge dry-runs. A longer state period is H0.2. The privacy-officer role is H0.3. Real-data tuning is INT-6 |
| 25 | Claims/utilization/quality unused | 0/5 | `domain.caregap` | Scaffold | Two demonstration measures run on synthetic events in tests. Nothing in the service calls them. A score cannot close or exclude a gap. `owners_assigned` is false because every measure is `draft_needs_owner` |
| 26 | Minors/proxies | 0 | H0.2, `domain.clinical_review` | Scaffold | `population_scope` leaves minors and proxies unset. `assert_in_scope` would refuse a minor or a proxy, and nothing in the service calls it, so **intake does not refuse either one**. H0.2 stays open |
| 27 | Single-revision conflicts | 2/4 | version columns in `persistence.models`, checks in `persistence.services` | Done | Every update of a referral or an appointment names the version it read. When two people change one record at once, the second gets `409 version_conflict` and nothing is overwritten. The booking worker follows the same rule. Tested with real overlaps on PostgreSQL (`test_postgres_integrity.py`) |
| 28 | Idempotency retention, replay, reset, rate limits | 1 | `homereach.api`, `persistence` | Done | The same key and payload replay the original result. The default replay window is 48 hours. Expired receipts are kept 30 days, then eligible for purge. Rate limits are shared through the database (ADR-0007). Reset is refused in production. Unauthenticated floods wait on the edge, and the staging plan is not applied |
| 29 | Stray "wallet" text | 1 | CI step in `repo-hygiene` | Done | Scans product code only (backend, frontend, science sources) |
| 30 | Graphic corrections | 1 | `docs/architecture.md` | Done | |
| 31 | Live prototype review | 1 | H1.1 | Human | |
| 32 | Authorization matrix + negative tests | 2 | `homereach.policy`, `tests/test_policy_audit_observability.py` | Done | |
| 33 | Cross-system state machine, source of truth, precedence | 0/2/3/4 | `domain.statemachine`, `domain.machines`, `integration.ingest` | Done | |
| 34 | Proxy authority, clinical-review protocol | 4 | `domain.clinical_review` | Scaffold | The representative check and the review protocol are written and tested, and nothing in the service calls them. A reviewer can clear a clinical review, but the disposition is not checked against the protocol, and the reviewer id is taken from the request. Protocol content needs clinical approval |
| 35 | Offline whitelist, lease, safe mode | 4 | `domain.offline`, `frontend/src/offline` | Done | The UI and the server allow only check-in, check-out and a short note, and only while the lease is valid. Booking, scores and the other denied actions stay off. Nothing is written to browser storage. A persistent store is not built (H4.1) |
| 36 | Browser caches, local-data purge | 2/4 | `api.guards` (no-store), `frontend` | Done | Nothing is written to browser storage. Offline visits and unsent events are held in memory and go at sign-out, session end or reload |
| 37 | Score instance lifecycle | 5/6 | `persistence.scores`, `api.scoring_routes` | Done | |
| 38 | Shared-resource reservations | 4 | `persistence.services`, the no-overlap constraint in the database | Done | `domain.reservations` is a tested model of the rule, not the code that books. The time of a cancelled or moved visit stays held until the source has let it go |
| 39 | Closed-loop notifications, lone-worker | 4 | `domain.notifications`, `integration.notices`, `runbooks/lone-worker.md` | Done | The worker records confirmation, reschedule and cancellation notices. It does not check consent or quiet hours first (gap 13). Delivery is not acknowledgement. A failed delivery opens a manual task. The lone-worker drill is still H4.1 |
| 40 | Risk ranking vs. benefit | 5/6 | `science.metrics`, `science.experiment`, `scoring.experiment` | Done | Support offers are ordered by risk. `support_benefit` refuses to turn that score into a treatment effect. A real pilot is still H6.1 |
| 41 | Recovery fencing | 2/7 | `persistence.epoch`, `runbooks/backup-restore.md` | Done | Signed epoch in the database, optional floor, and a high-water file outside the database (`HOMEREACH_EPOCH_SEEN_FILE`, required in production) so a restart still detects an older restored epoch. Scheduled backups and the drill in the target environment are H2.2 |
| 42 | Audit integrity, correlation | 2 | `homereach.audit`, `persistence.audit_sink` | Done | A refusal of someone's first request is recorded too |
| 43 | Artifact provenance | 2 | CI SBOM per component, hashed lockfiles, `pip-audit`, pinned actions, `scoring.provenance` | Done | CI publishes a CycloneDX SBOM per component and runs pip-audit on the lockfiles. `kms_connected` is false. The committed model is dev-signed and production refuses it. Keys come from mounted files (ADR-0005). A managed key service is H2.1 |
| 44 | API breaking-change policy | 2/7 | `docs/governance/api-lifecycle.md`, openapi and type drift CI | Done | Structural breaking-change check against the base branch in CI (`api.openapi_compat`) |
| 45 | Locales and translation governance | 0/2/4 | `frontend/src/i18n`, `docs/governance/localization.md` | Done | `SUPPORTED_LOCALES` is English only and `TRANSLATION_OWNER` is null. A second locale file fails CI. H0.7 stays open |

## Known gaps found while writing this table

These are real follow-ups, not paperwork:

Fixed since this table was written: workspace reset is refused in production and keeps the disclosure log, score display log and
audit chain; job claims carry a signed recovery epoch that the API and workers enforce, and the epoch now lives in the database
(`system_state`, advanced by a platform-admin endpoint).

Still open:

1. HL7 v2 and X12 text is refused with no fields. INT-3 builds a parser only for message types a partner supplies, and none have
   been supplied. The change feed and the analytical store are built (INT-4).
2. The retention purge job and legal holds exist. When `HOMEREACH_RETENTION_DAYS` is unset, the working periods in
   `governance/owner-decisions.md` apply (closed referrals 2192 days). A host can run one dry-run tick
   (`python -m homereach.scheduler`, off unless `HOMEREACH_SCHEDULER=on`). This repository does not start that process on a
   clock, and the tick never executes a purge. A state that requires longer is still H0.2. No purge has been executed against
   a database.
3. An older epoch after a restore is detected automatically: the database epoch is compared with the configured floor, with the
   highest epoch this process has seen, and with the high-water file outside the database, and that shows in `/readyz`, a metric
   and alert `RecoveryEpochBehind`. A restart still notices a restored older epoch when the file is set. Still open: scheduled
   backups, and a restore drill in the target environment (H2.2).
4. Some rules are written and tested but nothing in the running service calls them: contact consent and quiet hours (13), the clinical-review
   protocol and representative check (34), the minor and proxy check (26), patient-rights requests (8), EVV (9) and care-gap measures (25).
   Those rows say **Scaffold**. They said Done until this was checked.

The remaining work toward production is organised in [roadmap.md](roadmap.md).

(The OpenAPI breaking-change check and the "wallet" text guard are now in CI.)
