# Runbook: application downtime

Status: **draft, unapproved.** Owner: operations leader with clinical lead (H4.1 drill). Until a drill passes, treat the
steps below as a proposal.

## Before downtime (routine)

- Generate the downtime schedule on a cadence set by operations (`GET /api/v1/export/downtime-schedule`). It contains the minimum
  needed for visits and safety contacts and is a protected document: store and destroy it per `../governance/retention.md`.
- Confirm each clinician knows the phone/paper check-in path and the lone-worker rule in `lone-worker.md`.

## During downtime

1. Declare downtime; the incident lead posts the staff message from the degraded-mode catalog for the failed dependency.
2. Visits continue from the printed schedule. Safety check-ins continue by phone to the named contact.
3. Record every visit, change and cancellation on the paper log with time, person and reason.
4. Do not promise bookings as confirmed. Anything new is "pending until the system is back".
5. Scores are not part of downtime procedures. Nothing is delayed or reordered because a score is missing.

## After downtime

1. Platform confirms recovery per `backup-restore.md` (including the fencing step if a restore occurred).
2. Back-enter the paper log. Offline/late entries use the sync path (`POST /api/v1/offline-sync`) where a lease applies; entries
   outside a valid lease are entered by a coordinator with a reason.
3. Run `GET /api/v1/reconciliation/report` and resolve findings per `reconciliation.md`.
4. Destroy the printed schedule and paper log according to retention policy and record that it was done.

## Drill record (to complete)

Date, participants, time to switch to paper, time to back-enter, gaps found, owner sign-off. **Empty: H4.1 is Open.**
