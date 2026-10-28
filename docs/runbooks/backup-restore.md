# Runbook: backup, restore and recovery fencing

Status: **targets set; drill not done. No restore has ever been performed in a real environment (H2.2 Open);** a rehearsal on throwaway containers runs in CI (below). The hours are the owner's working targets (`../governance/owner-decisions.md`). 45 CFR 164.308(a)(7) requires the plans and a periodic test. It does not set the hours, and H0.8 stays open until a drill on the target environment meets them.

| Item | Value |
| --- | --- |
| RPO (maximum acceptable data loss) | 1 hour |
| RTO (maximum acceptable downtime) | 4 hours |
| Backup frequency and retention | at least hourly; kept at least as long as the records inside (`../governance/retention.md`). A restore re-applies purges |
| Restore drill cadence | at least annually, and after a material change |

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
its stored epoch is lower than the floor, lower than an epoch this process has already seen, or lower than the high-water file:

- `GET /readyz` shows `recovery_epoch: behind` (the instance stays ready: taking the API down would remove the endpoint you need to fix it).
- `GET /api/v1/system/recovery-epoch` returns `"behind": true`.
- `homereach_recovery_epoch_behind` is 1, and the `RecoveryEpochBehind` alert pages after 5 minutes. The API also logs an error at startup.

The high-water file is `HOMEREACH_EPOCH_SEEN_FILE`. It lives outside the database backup and only rises, so a restart after a
restore still reports `behind`. Production refuses to start without it. With the file unset (local development), a restore is
noticed only by instances that were running before it, and the floor from your deployment records is the other durable guard.
Advancing clears `behind` and raises the file.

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

## Rehearsal in CI (not the drill)

`scripts/restore-drill.ps1` walks the steps above on every build, against the built image and a throwaway PostgreSQL: back up with
`pg_dump` (custom format), keep writing and advance the epoch, stop everything and keep the damaged database, restore with
`pg_restore` into a brand new database, then check that the schema is at head, the audit chain verifies end to end, the restored
database holds exactly what the backup held (same chain head, nothing newer), row-level security is still forced on every tenant
table, and that an API started with the floor reports the epoch as behind until it is advanced once. It also damages the restored
chain to show the check can fail. Run it yourself with `./scripts/restore-drill.ps1` (needs Docker).

What it proves is that the procedure and tooling work against real processes. What it does **not** prove: backups from the chosen
backup service, point-in-time recovery, restore at production size or under traffic, that anyone can do this from the runbook under
pressure, or any RPO or RTO (it prints its timings for a few hundred rows; they mean nothing for sizing). It also records one limit
honestly: an API started with no floor and no high-water file reports `ok` after a restart, which is why production requires the file
and why the floor from your deployment records is still set before workers start.

## Drill record (to complete)

Measured restore time, data-loss window, defects found, owner sign-off. **Empty.** The CI rehearsal above does not fill this in: the
record is for a drill in the target environment, run by the people who would do it for real.
