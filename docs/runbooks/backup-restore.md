# Runbook: backup, restore and recovery fencing

Status: **draft, unapproved. No restore has ever been performed (H2.2 Open).** RPO/RTO are **not decided** (H0.8); the values
below are blanks for the platform owner, not targets engineering has chosen.

| Item | Value |
| --- | --- |
| RPO (maximum acceptable data loss) | _to be set by platform operations_ |
| RTO (maximum acceptable downtime) | _to be set by platform operations_ |
| Backup frequency and retention | _to be set; must agree with `../governance/retention.md`_ |
| Restore drill cadence | _to be set_ |

## Known gap: fencing is a procedure, not yet code

Job claims are signed, expiring and single-command (`homereach.integration.jobs`), which limits how long a pre-restore job can act,
but the repo has **no recovery-epoch/fencing-token check** yet. Until one is built (follow-up, Appendix A #41), step 5 below is
enforced only by rotating `job_key` at restore time so every outstanding claim fails verification. Do that, and do not start
workers until it is done.

## Restore

1. Declare downtime (`downtime.md`). Stop all workers and the API write path.
2. Preserve the damaged database and the audit chain for investigation before restoring over anything.
3. Restore to a new instance from the chosen backup. Apply migrations to head only if required; do not skip any.
4. Verify: row-level security still forced on every tenant table, audit chain links verify end to end, no gap in the ingest
   cursor, outbox state consistent.
5. **Fence before any worker starts:** rotate `job_key` (and advance the recovery epoch once that exists). Jobs claimed before the
   restore must be refused so they cannot replay side effects (for example duplicate bookings or messages).
6. Start workers, then reopen the API. Run `reconciliation.md` immediately; expect findings for data between the backup and the
   failure and resolve them against the source systems.
7. Scoring stays at shadow (or off) until monitoring windows have refilled and `model-rollback.md` checks pass.

## Never

Accept writes on a stale replica; start workers before fencing; restore over unpreserved evidence; mark the restore verified
without the audit-chain check.

## Drill record (to complete)

Measured restore time, data-loss window, defects found, owner sign-off. **Empty.**
