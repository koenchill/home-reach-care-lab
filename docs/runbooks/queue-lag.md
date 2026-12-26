# Runbook: queue lag

Status: **draft, unapproved.** Owner: integration on-call (backup: platform lead). SLI `queue_lag`: age of the oldest outbox event
that is due and not finished, target under 5 minutes. Alert: `QueueLagHigh` (a page). SLI `outbox_dead`: events that exhausted
retries, target zero. Alert: `OutboxDead` (a ticket). A dead event is not lag, so the page goes quiet when the event gives up and
the ticket is what stays.

`homereach_queue_oldest_age_seconds` counts from the moment an event was due (`available_at`), not from when it was created, so an
event waiting out a retry back-off does not count as lag. `homereach_outbox_events{status}` shows how many events are `pending`,
`processing`, `done` and `dead`.

## Steps

1. Is anything processing? If `pending` is growing and `processing` is 0, the write-back worker is not running. Start it
   (`run_writebacks`) and check why it stopped.
2. Is one event holding the line? Retries back off and an event goes `dead` after repeated failure, so a growing `dead` count is a
   failing dependency (usually the scheduling system). Check `degraded-modes.md` for the source row.
3. Lease expiry: `expire_leases` moves a booking the source never answered to `unresolved`. It does not free the time; the reconciliation
   owner does (`reconciliation.md`). If it has stopped, those bookings wait with no owner; run it.
4. After the dependency recovers, dead events are **not** retried automatically. A person reviews them with the source owner first:
   replaying a write-back that already succeeded creates a duplicate booking. Idempotency keys protect most cases; do not rely on that.
   A dead `schedule.cancel_source` event means the source refused or never answered a cancellation. The time stays held. Cancel the
   booking in the source system; the next `job.reconcile` pass frees the time and marks the event done.

## Never

Delete outbox rows to clear the alert. They are the record of what was and was not sent.
