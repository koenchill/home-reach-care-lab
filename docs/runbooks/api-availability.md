# Runbook: API availability

Status: **draft, unapproved.** Owner: platform on-call (backup: platform lead). SLI `api_availability`: non-5xx responses over all
API responses, 30 days, target 99.9%. Alert: `ApiAvailabilityBurn` (error budget burning more than twice as fast as allowed, over 1 hour).

Probes (`/healthz`, `/readyz`, `/metrics`) are not counted. Only real API traffic is.

## First five minutes

1. Is it all routes or one? In the metrics, group `homereach_http_requests_total{status=~"5.."}` by `route`. One route points at a code
   path or a dependency of that route; all routes point at the platform.
2. `GET /readyz` on each instance. It names the failing check (`database`, `schema`, `recovery_epoch`, `keys`, `model`) and nothing else.
   - `database: fail`: the database is unreachable or refusing. Check the database first; the API cannot fix this. See `degraded-modes.md`.
   - `schema: fail`: a release went out without its migration. Run the deploy order in `docs/configuration.md`, or roll back the image.
   - `recovery_epoch: fail`: see `backup-restore.md`.
   - `recovery_epoch: behind` is not a failure (the instance stays ready) but means a restore has not been fenced: see `backup-restore.md`.
   - `keys: stale`: not an outage (the old keys are still serving) but fix the key folder; see `key-rotation.md`.
3. Did a deploy just happen? If yes, roll back the image first and investigate afterwards. Schema changes are expand/migrate/contract,
   so the previous release works with the new schema.
4. Find a failing request in the logs. Every line is JSON with `request_id`, `route`, `status`. Error responses carry the same
   `request_id` in the `X-Request-Id` header, so a user report can be matched to a log line. Exception messages are never logged; use
   `exc_type` and `frames`.

## If it will not recover quickly

Declare downtime and follow `downtime.md` (paper/phone fallback and back-entry). Do not wait for a root cause before telling
operations that the application is unavailable.

## After

Write down the cause and what would have caught it earlier. If the cause was a missing alert, add it to `ops/alerts.yml`.
