# Runbook: degraded modes

Source of truth: `backend/src/homereach/domain/degraded.py` (served at `GET /api/v1/system/degraded-modes`).
This page summarises it for people; if they ever disagree, the code and its tests win, and this page must be fixed.

| Dependency | Keeps working | Stops | Recovery check | Owner |
| --- | --- | --- | --- | --- |
| Source system | Viewing referrals, scheduling from current data, downtime export | New referrals, source corrections | Ingest cursor advances; counts report matches | Operations leader |
| Scheduler | Proposals, local pending reservations, downtime export | Source confirmation of bookings | Outbox drains; no unresolved appointment without a finding | Reconciliation owner |
| Scoring | All workflows and queue order | Score display, new scores | Artifact verifies; golden vectors pass; drift below action | Applied scientist |
| Notifications | Scheduling, visits, manual outreach | Automated reminders | Provider health passes; queued messages respect quiet hours and consent | Operations leader |
| Primary database | Pre-generated downtime export; phone/paper | All reads/writes | Restore verified against audit chain; fencing advanced | Platform admin |
| Identity provider | Existing sessions until expiry | New sign-ins | Provider health and test sign-in; revoked sessions stay revoked | Platform admin |
| Evidence store | Scheduling of already-verified referrals | Recording new verification evidence | Evidence write and hash read-back succeed | Operations leader |
| Analytics warehouse | All operational workflows | Monitoring windows, new score inputs | Windows meet minimum sample again | Applied scientist |

Each entry also lists actions that must **never** happen while degraded (for example showing a pending booking as confirmed, or
falling back to shared accounts during an identity outage). Read the catalog entry before improvising.

Related: `downtime.md`, `backup-restore.md`, `model-rollback.md`, `reconciliation.md`.
