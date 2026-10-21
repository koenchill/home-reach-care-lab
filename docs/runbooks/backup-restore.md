# Runbook: backup, restore and recovery fencing

Status: **draft, unapproved. No restore has ever been performed (H2.2 Open).** RPO/RTO are **not decided** (H0.8); the values
below are blanks for the platform owner, not targets engineering has chosen.

| Item | Value |
| --- | --- |
| RPO (maximum acceptable data loss) | _to be set by platform operations_ |
| RTO (maximum acceptable downtime) | _to be set by platform operations_ |
| Backup frequency and retention | _to be set; must agree with `../governance/retention.md`_ |
| Restore drill cadence | _to be set_ |

## How fencing works

Every job claim is signed, expiring, single-command **and carries the recovery epoch it was issued under**. The API
and workers read the **current epoch from the database** (table `system_state`, shared by every instance) and refuse any claim
whose epoch is lower, even if its signature is valid and it has not expired. The epoch is part of the signed payload, so it
cannot be raised by editing a claim. Rotating the `job` key (`key-rotation.md`) is still the stronger step if a key may have leaked (see `breach-response.md`).

- Read it: `GET /api/v1/system/recovery-epoch` (platform admin). Advance it: `POST /api/v1/system/recovery-epoch/advance` with
  `{"expected_epoch": <current stored value>, "rationale": "..."}`. It moves to **one above the highest epoch known** (the stored
  value, the floor, or the highest this instance has seen), which is one step in ordinary use. It is audited, and answers 409 if the
  expected value is stale, so a retry or a second operator cannot advance twice.
- The setting `HOMEREACH_RECOVERY_EPOCH` is an optional **floor**: the effective epoch is `max(stored, floor)`. It can only raise
  the bar, never lower it.

**Restore caveat:** a restored database carries the epoch it had when the backup was taken. If the epoch was advanced after that
backup, the restored value is lower than claims issued since may carry. Before restarting, set the floor to the highest epoch ever
used (from your deployment records), then advance. Whoever issues job claims must read the new epoch and sign it into new claims.

**Detection.** The API reports the situation instead of relying on someone remembering the caveat. The database is **behind** when
its stored epoch is lower than the floor, or lower than an epoch this process has already seen:

- `GET /readyz` shows `recovery_epoch: behind` (the instance stays ready: taking the API down would remove the endpoint you need to fix it).
- `GET /api/v1/system/recovery-epoch` returns `"behind": true`.
- `homereach_recovery_epoch_behind` is 1, and the `RecoveryEpochBehind` alert pages after 5 minutes. The API also logs an error at startup.

Limits: with no floor set, a restore is noticed only by instances that were running before it (the high-water mark is in memory and
is lost on restart). The floor from your deployment records is the durable guard, so set it. Advancing clears `behind`.

## Restore

1. Declare downtime (`downtime.md`). Stop all workers and the API write path.
2. Preserve the damaged database and the audit chain for investigation before restoring over anything.
3. Restore to a new instance from the chosen backup. Apply migrations to head only if required; do not skip any.
4. Verify: row-level security still forced on every tenant table, audit chain links verify end to end, no gap in the ingest
   cursor, outbox state consistent.
5. **Fence before any worker starts:** apply the floor caveat above if needed (`/readyz` showing `recovery_epoch: behind` means it is), then call
   `POST /api/v1/system/recovery-epoch/advance` once (and rotate the `job` key, see `key-rotation.md`, if a key may be exposed). Jobs claimed before the
   restore are then refused, so they cannot replay side effects (for example duplicate bookings or messages). Confirm with
   `GET /api/v1/system/recovery-epoch` before starting workers.
6. Start workers, then reopen the API. Run `reconciliation.md` immediately; expect findings for data between the backup and the
   failure and resolve them against the source systems.
7. Scoring stays at shadow (or off) until monitoring windows have refilled and `model-rollback.md` checks pass.

## Never

Accept writes on a stale replica; start workers before fencing; restore over unpreserved evidence; mark the restore verified
without the audit-chain check.

## Drill record (to complete)

Measured restore time, data-loss window, defects found, owner sign-off. **Empty.**
