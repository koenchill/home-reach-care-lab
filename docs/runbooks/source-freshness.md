# Runbook: source freshness

Status: **draft, unapproved.** Owner: integration on-call (backup: platform lead). SLI `source_freshness_p95`; alert
`SourceStale` (over 15 minutes for 15 minutes). The exported number, `homereach_source_age_seconds`, is the age of the **least
recently advanced ingest cursor** across all tenants and sources. That is the worst case, so it is stricter than a p95. It is absent
(and `homereach_sli_measured{sli="source_freshness_p95"}` is 0) when no source has ever been ingested.

A stale source means the schedule shown to staff may not match the source system. It does not mean the application is down.

## Steps

1. Is the ingest job running? The cursor moves only when `run_ingest` finishes a batch. A job that is not scheduled looks the same as
   a source that is silent. Check the scheduler first.
2. Is the source system reachable? Ask the source owner (named in the H3.1 sign-off) before assuming it is ours.
3. Are events arriving but being held back? `GET /api/v1/reconciliation/report` shows counts by inbound status. A rising number of
   `quarantined` or `pending_identity` events means events are arriving and being refused, which is a mapping or identity problem,
   not freshness. Follow `reconciliation.md`.
4. Is the cursor stuck behind one bad event? Look for the same `source_ref` repeating in the logs.

## While it is stale

Staff must be told that the schedule may be out of date (see `degraded-modes.md`, source system row). Do not hand-edit the cursor to
make the alert go away.
