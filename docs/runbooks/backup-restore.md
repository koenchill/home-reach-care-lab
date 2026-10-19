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
(`HOMEREACH_RECOVERY_EPOCH`, setting `recovery_epoch`) and workers (`JobContext.min_epoch`) refuse any claim whose epoch is lower
than the current one, even if its signature is valid and it has not expired. The epoch is part of the signed payload, so it
cannot be raised by editing a claim. A restore therefore raises the epoch by one and issues new claims; old ones are dead.
Rotating `job_key` is still the stronger step if a key may have leaked (see `breach-response.md`).

Not yet in code: the epoch is an operator-set value, not stored in the database, so an operator must set the same value on every
API and worker instance. Verify that all instances report the new value before step 6.

## Restore

1. Declare downtime (`downtime.md`). Stop all workers and the API write path.
2. Preserve the damaged database and the audit chain for investigation before restoring over anything.
3. Restore to a new instance from the chosen backup. Apply migrations to head only if required; do not skip any.
4. Verify: row-level security still forced on every tenant table, audit chain links verify end to end, no gap in the ingest
   cursor, outbox state consistent.
5. **Fence before any worker starts:** raise `recovery_epoch` by one on every API and worker instance (and rotate `job_key` if a
   key may be exposed). Jobs claimed before the restore are then refused, so they cannot replay side effects (for example
   duplicate bookings or messages).
6. Start workers, then reopen the API. Run `reconciliation.md` immediately; expect findings for data between the backup and the
   failure and resolve them against the source systems.
7. Scoring stays at shadow (or off) until monitoring windows have refilled and `model-rollback.md` checks pass.

## Never

Accept writes on a stale replica; start workers before fencing; restore over unpreserved evidence; mark the restore verified
without the audit-chain check.

## Drill record (to complete)

Measured restore time, data-loss window, defects found, owner sign-off. **Empty.**
