# Runbook: scheduled retention purge

Status: **draft, unapproved. Never run in a real environment.** Owner: privacy officer (`priv-1`), with platform operations.
The working periods apply when `HOMEREACH_RETENTION_DAYS` is unset (`../governance/owner-decisions.md`). H0.2 and H0.3 stay open.

## What runs

`python -m homereach.retention` (in the same image as the API) purges **one tenant** under **one signed claim**. It reads its
settings from the environment exactly as the API does: database, key folder, recovery epoch floor and `HOMEREACH_RETENTION_DAYS`
(see `../governance/retention.md` for the classes and what each removes).

| Mode | Command | Effect |
| --- | --- | --- |
| Dry run (default) | `python -m homereach.retention --tenant T --claim-file -` | Counts what would go, per class and per reason kept. Deletes nothing. Writes one audit entry (`result: dry_run`). |
| Execute | the same plus `--execute --approval-ref REF` | Deletes. The audit entry records `executed`, the counts, the periods and `REF`. |

Exit status: `0` done, `1` refused or failed, `2` misuse (for example `--execute` without `--approval-ref`). The report is one JSON
line on standard output: counts and reasons only, never identifiers. The outcome is also one integer in `system_state` per tenant
(1 finished, 0 refused or failed; the key is a hash of the tenant id and `updated_by` is the tenant id). A tenant that has never run
has no row. The row is as trustworthy as the database.

## Safety rules the command enforces

- Executing needs `--approval-ref`, the reference of the written approval of the periods. A dry run does not.
- Executing with `HOMEREACH_RETENTION_DAYS` set to empty is refused as a probable mistake. A dry run then reports each class as `no_period_configured`. Unset uses the working periods.
- The claim must be for command `job.purge`, name the same tenant as `--tenant`, be unexpired (at most one hour) and not predate the
  current recovery epoch. Anything else is refused, and the refusal is audited, before any data is read.
- A legal hold always wins: a tenant hold skips every class, patient and referral holds keep those records and are counted as blocked.
  They also keep the idempotency receipts and outbox events that name a held referral or one of its visits. A hold on a patient follows
  the patient when an identity review links two records.
- The audit chain, the disclosure log and the score display log are never purged.

## Getting a claim

The issuer (not the API, not the worker) signs it, with the current epoch from `GET /api/v1/system/recovery-epoch`:

```
python -m homereach.security.claims issue --keys ISSUER_DIR --log issued.jsonl --operator NAME \
    --job-id purge-2026-11 --tenant T --command job.purge --ttl-minutes 30 --epoch N > claim.txt
```

Pass the claim by file or standard input, never as a command-line argument (other users can read process arguments), and delete it
afterwards. Attributing a claim to an authenticated person or workload needs the identity provider (H2.1).

## Scheduling

The scheduler belongs to the hosting platform (H2.1), so none is built here. Any scheduler that can run the image and hand it a
fresh claim will do (a container platform's scheduled job, or a cron entry on the issuer's host). Rules for how to schedule it:

1. **Schedule dry runs only.** A recurring dry run gives the privacy officer counts to review. Do not schedule `--execute`: an
   execution should be a deliberate, approved act with its own claim and its own `--approval-ref`.
2. A claim lasts at most an hour, so the scheduler must obtain a new one for each run. A job that cannot get one fails closed.
3. A non-zero exit is a failed run. The command stores that, per tenant, and the API counts it (`homereach_retention_runs_failed`, alert
   `RetentionRunFailed`, a ticket). A later run that finishes clears that tenant. **A run that cannot open the database stores nothing**,
   so the scheduler must also alert on a non-zero exit; that is the only signal for that case. Nothing pages anyone until alert routing
   exists (H2.1, H0.8).
4. Run it per tenant; each tenant needs its own claim.

## First real execution

1. The working approval reference is `owner-decisions-2026-10-23`. A state that requires longer than 2192 days, or a compliance signature, still has to raise the periods first (H0.2, H0.3, GOV-3).
2. Leave `HOMEREACH_RETENTION_DAYS` unset to use the working periods, or set it to the JSON object. The API also reads it, and only to check that it parses at startup.
3. Run a dry run in staging; the privacy officer reads the counts and the `blocked` reasons and confirms holds are respected.
4. Take a verified backup first (`backup-restore.md`). A restore must not bring purged data back without purging again.
5. Execute with `--approval-ref`. Check the audit entry and run the audit chain verification (`audit-integrity.md`).
6. Record the counts and the sign-off next to the approval. Reconcile (`reconciliation.md`) if closed referrals were purged.

## Evidence

`backend/tests/test_retention_runner.py` (dry-run default, approval required, empty-period refusal, claim refusals, epoch fencing,
legal hold, no identifiers), `backend/tests/test_retention_legal_hold.py` (what each class removes and keeps) and
`backend/tests/test_disclosures_and_holds.py` (nothing about a purged referral is left in any table except the logs kept on purpose, holds
  after an identity link, held receipts and events). `test_postgres_integrity.py` runs the same path under row-level security.
