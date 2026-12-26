# Observability

What the application exports, how each SLI in `backend/src/homereach/observability/slo.py` is measured, and what is **not**.
Setting names are in `configuration.md`; alert rules are in `ops/alerts.yml`; the response for each alert is in `runbooks/`.

## Endpoint

`GET /metrics` (Prometheus text format) exists only when `HOMEREACH_METRICS_TOKEN` is set, and requires it as a bearer token. It
returns aggregates only: counts, ages and maxima across tenants. No tenant, user or record identifier is ever a label or a value. Label
values come from fixed sets: the route *template* (never the URL), the HTTP method, the status code, and named outcomes.

`/healthz`, `/readyz` and `/metrics` are not counted in the request metrics. A request the guards reject before routing (oversized,
wrong content type, disallowed origin) and a path that matches no route are counted under the route label `unmatched`.

## SLI to metric

| SLI | Metric | How |
| --- | --- | --- |
| `api_availability` | `homereach_http_requests_total{method,route,status}` | Non-5xx over all, from the first middleware (so guard rejections and escaped exceptions count) |
| `api_latency_p95` | `homereach_http_request_duration_seconds` (histogram, 0.5 s bucket edge) | Measured inside the application; excludes load balancer and network |
| `source_freshness_p95` | `homereach_source_age_seconds` | Age of the least recently advanced ingest cursor: the **worst case**, stricter than p95. Absent until some source has been ingested |
| `queue_lag` | `homereach_queue_oldest_age_seconds`, `homereach_outbox_events{status}` | Age past `available_at` of the oldest pending or processing event, so retry back-off is not lag |
| `outbox_dead` | `homereach_outbox_events{status="dead"}` | Events that exhausted retries. They are not lag, so `QueueLagHigh` goes quiet when one gives up; `OutboxDead` is the ticket that stays. Zero when none are dead. Unreadable is unmeasured, not zero |
| `identity_review_overdue` | `homereach_identity_reviews_overdue` | Pending identity reviews older than 24 hours. That is the working reading of the daily step in the reconciliation runbook, not a legal deadline. A decided review is not counted. Zero when none are that old. Unreadable is unmeasured, not zero |
| `inbound_quarantine_overdue` | `homereach_inbound_quarantined_overdue` | Quarantined inbound events older than 24 hours. That is the working reading of the daily look in the reconciliation runbook, not a legal deadline. An applied, superseded or duplicate event is not counted, and one still inside the day is not counted. Nothing is retried or edited. Zero when none are that old. Unreadable is unmeasured, not zero |
| `referral_past_sla` | `homereach_referrals_past_sla` | Referrals that have reached the existing timer for their state (`domain/readiness.py`). The same set the workspace lists as `stale_holds`. Reaching the timer counts; one still inside it does not. A state with no timer is not counted. Zero when none have reached it. Unreadable is unmeasured, not zero |
| `unreconciled_reservations` | `homereach_unreconciled_reservations` | Appointments in `unresolved` for more than 1 hour. The SLI text says "reconciling"; `unresolved` is the state that means reconciliation could not close it |
| `model_abstention_rate` | `homereach_score_requests_total{outcome}` | `abstained` = model unavailable or expired, or inputs outside the model's contract. Per process; use `increase()` |
| `model_input_drift_psi` | `homereach_model_input_psi_max` | Largest PSI, last 7 days against the 30 before, per tenant, recomputed hourly. Needs 200 scores per window; below that it is **absent** |
| `audit_chain_integrity` | `homereach_audit_chain_failures`, `homereach_audit_chain_verified_seq` | New records each scrape; a full pass every 6 hours, inside a scrape (default) or as a scheduled job (`HOMEREACH_AUDIT_FULL_PASS=job`, which also exports `homereach_audit_full_pass_age_seconds`). A failure is latched until restart |
| `audit_chain_lock_timeout` | `homereach_audit_chain_lock_timeouts_total` (also `homereach_audit_chain_lock_wait_seconds`) | Requests this process refused after waiting 3 seconds for the chain lock. The HTTP answer is the ordinary storage `503`; the counter is what distinguishes it. The histogram includes those waits. This process only, reset on restart. See `runbooks/audit-integrity.md` and `adr/0008-audit-chain-throughput.md` |
| `break_glass_review_overdue` | `homereach_break_glass_reviews_overdue` (also `homereach_break_glass_grants_total`, `homereach_break_glass_uses_total`) | Grants not reviewed within 72 hours of ending (ID-4). The counters give a real-time signal that emergency access was taken or used |
| `suspension_unconfirmed_overdue` | `homereach_suspensions_unconfirmed_overdue` | Suspensions that nobody in the other access role confirmed within 72 hours (ID-4 dual control). Also blocks signing off the access review; see `runbooks/access-confirmation.md` |
| `countersign_lapsed` | `homereach_countersignatures_lapsed` | Sign-offs that needed the other role and were neither countersigned nor withdrawn within 7 days. The 7 days are the existing working rule. A sign-off still inside the window is not counted. Zero when none have lapsed. Unreadable is unmeasured, not zero |
| `recovery_epoch_behind` | `homereach_recovery_epoch_behind`, `homereach_recovery_epoch_stored` | 1 when the database epoch is below the configured floor, below one this process has already seen, or below the high-water file `HOMEREACH_EPOCH_SEEN_FILE` (a restore not yet fenced). The file is outside the database, so a restart still notices. With the file unset, only the floor survives a restart |
| `missed_checkout_alerts` | `homereach_safety_alerts_overdue` (also `homereach_safety_alerts_raised_total`) | Alerts not acknowledged within the primary window (10 minutes after planned end plus grace), **plus** visits with a clinician still on site past that point (checked in and not checked out, whatever the booking's state) that have no alert row yet, so it does not depend on anyone having looked. Counts only; nobody is paged until the alert manager is wired (H2.1) |
| `retention_run_failed` | `homereach_retention_runs_failed` | Tenants whose latest retention purge was refused or failed. A tenant that has never run is not counted (nothing is scheduled until hosting). Unreadable is unmeasured, not zero. See `runbooks/retention-purge.md` |

## Change-feed lag (not an SLI)

`homereach_cdc_lag_seconds` is the age of the oldest captured change that has not been copied into `analytical_fact`.
`homereach_cdc_unpublished` is how many such changes there are, across tenants. Both are 0 when the feed is caught up. If the
tables cannot be read, the series are absent rather than a healthy zero. There is no alert and no paging. Publishing is
`job.publish_analytical`; nothing schedules it until there is hosting (H2.1).

## Identity counters (not an SLI)

`homereach_identity_authentications_total{result}` and `homereach_identity_rejections_total{reason}` count OIDC tokens on this
process. `accepted` means the token verified and the session was usable. `revoked` means it verified and the session was then ended
(local suspension, back-channel logout, staff sign-out, or the in-memory set). A refusal stays a generic 401; the reason code is the label and the
log line `oidc rejected`. Reasons are a fixed set (`audience`, `expired`, `mfa_required`, and the others in `api/oidc.py`); anything
else is `other`. The development token is not counted. This is not the provider's interactive sign-in count: a person who stays
signed in is counted on every request. The counters reset when the process restarts. There is no alert.

`homereach_sli_measured{sli="..."}` is 1 or 0 for every SLI. **A 0 means "not measured", never "healthy".** The model SLIs read 0
while scoring is off and `source_freshness_p95` reads 0 until an ingest source exists. The `SliUnmeasured` alert covers only the SLIs
that should always be measured, which now includes `missed_checkout_alerts` and `retention_run_failed`.

## How the database numbers are produced

Computed when `/metrics` is scraped, at most every 30 seconds, one tenant at a time inside a tenant transaction (so row-level security
stays on). Tenants are listed from the `tenant` table, which is deployment-wide. If the database cannot be read, the gauges are absent
and the SLIs read as unmeasured, rather than serving old values. The metrics endpoint costs one small aggregate query set per tenant per
30 seconds, plus hourly drift and the 6-hourly full audit pass, which reads the whole `audit_event` table.

The audit chain is read in batches of 5,000 records, so the memory the pass needs no longer grows with the chain (measured on a chain of
100,000 records: peak 138 MB read in one piece, 13 MB in batches of 5,000, same result and about the same time). **The time still grows
with the chain, and by default the pass still runs inside the scrape that is due, holding the metrics lock**: that scrape (and any
other that arrives meanwhile) takes as long as the pass.

**The pass can run as a scheduled job instead** (`HOMEREACH_AUDIT_FULL_PASS=job`; the default is still `scrape`, so nothing changes
until a deployment opts in). `python -m homereach.audit.fullpass run` verifies the whole chain in batches, in its own process, and stores
two numbers in `system_state` (the last record an intact pass verified, and the first bad record or 0, each with the time the job
finished). The scrape then never reads the chain from its start: it adopts the job's position (rebuilt from the record at that position,
so a record that has since gone missing is reported as a failure) and checks only what follows, which is cheap however long the chain is.
Three things to know:

- **The job must run.** Nothing else verifies the chain from the start in this mode. A missing result, or one older than
  `HOMEREACH_AUDIT_FULL_PASS_MAX_AGE_HOURS` (12 by default), makes `audit_chain_integrity` read as **unmeasured** (and
  `SliUnmeasured` raises a ticket after an hour); `homereach_audit_full_pass_age_seconds` shows the age. A failure already found stays
  reported however old the result is, and survives a restart until a later pass finds the chain intact.
- **The stored result is as trustworthy as the database.** An edit by someone who can also write `system_state` is not found this way;
  the anchors (`audit/anchor.py`) are the check that does not depend on the database.
- **Nothing schedules it yet.** There is no hosting (H2.1); a 6-hour interval is the documented one. Running it by hand, or in CI, works.

Not yet measured on PostgreSQL at production volumes.

## Logs

One JSON object per line on stderr in production (`HOMEREACH_LOG_FORMAT`). Fields: `ts`, `level`, `logger`, `msg`, and for each
request `request_id`, `method`, `route`, `status`, `duration_ms`. The `request_id` is the one returned in `X-Request-Id`. Redaction:
the message is pattern-scrubbed, extra fields are dropped to `[REDACTED]` unless on the allow-list in `observability/redaction.py`,
and exceptions are reduced to their type and the last few frames. Exception messages are never written. The container runs uvicorn with
`--no-access-log`, because its access log would print raw URLs (query strings) that the request log deliberately does not.

## What this does not do

- **No distributed tracing.** Requests carry `request_id` (per request) and `correlation_id` (across request, outbox and job) in logs and
  the audit chain and the outbox envelope (not in the request log line), which is enough to follow one business flow by hand. There are no spans or an OpenTelemetry exporter; that needs a
  collector, which depends on the hosting choice (H2.1).
- **No metrics from worker processes.** The jobs in `integration/jobs.py` have no process of their own yet; queue state is read from the
  database by the API, so it is correct, but a worker that is down is visible only through the lag it causes.
- **Per-process counters.** The request and abstention counters live in each API instance and reset on restart. Prometheus handles that
  for `rate()` and `increase()` as long as every instance is scraped.
- **Alert routing, on-call rotas and the ack/escalation clocks** (in `slo.py`) are not wired to anything. That is the alert manager and
  paging tool, chosen with the hosting (H2.1). The targets themselves are unaccepted proposals (H0.8).
