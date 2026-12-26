# Runbook: reconciliation

Status: **draft, unapproved.** Owner: reconciliation owner (named by operations; H3.1 source-owner sign-off applies).

## Principles

- The authoritative scheduler/EVV/source system wins on conflicts (precedence rules in `homereach.integration.ingest`).
- A pending booking is never shown as confirmed. A timeout is unresolved, not failed, until the source says so.
- Identity matches are never auto-merged. A human decides **link** or **distinct** (`identity.review`).

## Daily

1. The staff page `#/reconciliation`, or `GET /api/v1/reconciliation/report`: compare counts with the source owner's counts. A mismatch is a finding, not a rounding issue. The page is read-only. It does not resolve an appointment or edit an event.
2. Pending identity reviews: the staff page `#/identity-reviews`, or `GET /api/v1/identity-reviews`. Decide each one with a rationale
   (`POST /api/v1/identity-reviews/{id}/decision`, or the form on that page). Link only with evidence the records are the same person.
   An identifier conflict cannot be marked distinct. The page does not show identifiers.
   A review still pending 24 hours after it opened raises `IdentityReviewOverdue` (a ticket). Twenty-four hours is the working
   reading of this daily step. It is not a legal deadline, and a privacy officer has not reviewed it.
3. List appointments in `pending` or `unresolved`. For each, ask the source system and record the outcome
   (`POST /api/v1/appointments/{id}/resolve`). Never retry a timed-out write without its original idempotency key.
   A visit cancelled or moved here is also cancelled at the source, and its time stays held until the source says so. The page lists
   the ones still held. Where it says a person is needed, cancel the booking in the source system. The next reconciliation pass asks
   again and frees the time. Do not free it by editing a row: the source would still send a clinician.
4. Quarantined inbound events (same version, different content): the source owner explains; do not edit stored events.
   An event still quarantined 24 hours after it arrived raises `InboundQuarantineOverdue` (a ticket). Twenty-four hours is the working
   reading of this daily step. It is not a legal deadline, and a privacy officer has not reviewed it. The ticket does not retry the
   event and does not change the stored row. An event still inside the day is not counted.

## When counts still do not match

Stop closing referrals for affected sources, keep the ingest cursor where it is, open a ticket with the source owner, and
record the reason in the finding. Do not "fix" a count by deleting rows.

## Evidence

Each resolution creates an audit entry with actor, role, rationale and correlation ID.
