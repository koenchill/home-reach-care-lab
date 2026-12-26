# Releases and rollback (OPS-11)

Status: **procedure adopted; no release has been cut.** Cutting one is the repository owner's decision, and a tag does not mean
the system is approved for real patients (`human-gates.md` decides that, and every gate is still Open).

## What a release is

A tag `vMAJOR.MINOR.PATCH` on a commit of `main`, reached through the usual path: feature branch, pull request into `dev`, release
pull request `dev` into `main`. Until a second maintainer exists, the owner also does the release review and says so in the PR.
While there is no approval for real use, versions stay `0.x`.

## Before tagging

1. The release pull request is green on all required checks (`repo-settings.md`) and `docs/openapi.json` and the frontend types are
   current (CI checks both).
2. `CHANGELOG.md`: move **Unreleased** under the new version and date, start a new empty **Unreleased**. Every entry that needs a
   migration, a setting or a rollback precaution says so.
3. The table below has a row for every migration in the release. A test fails if one is missing.
4. Build the image from the tagged commit, record its digest in the release notes, and run the container smoke test
   (`scripts/container-smoke.ps1`). The SBOMs are produced by CI.
5. Read `human-gates.md`. State in the release notes which gates are still Open. A release never silences them.

## Deploying a release

The order in `configuration.md` ("Deploy order"): migrate as its own step, check the schema is at head, then roll out. Schema changes are
expand, then migrate, then contract, so the previous release keeps running against the new schema while the new one rolls out.

## Rolling back

Redeploy the previous image. **Do not run a down-migration**: the previous release works with the newer schema, and data written by
the newer release stays in tables the older one ignores. That is safe for the schema; it is **not** always safe for behaviour. Some
protections live in code that the older image does not have. Check the table before rolling back, and do the precaution in the right
column first.

| Migration | Added | What the previous release does without it | Before rolling back past it |
| --- | --- | --- | --- |
| 0001 | Core tables (referrals, appointments, state history, outbox, audit) | Cannot run | Not supported: restore from backup (`runbooks/backup-restore.md`) |
| 0002 | Integration tables (ingest, identity matching, reconciliation) | No integration workers | Not supported in practice; restore from backup |
| 0003 | Scores, experiments, interventions | No scoring | Keep scoring at `off` (`runbooks/model-rollback.md`) |
| 0004 | `system_state` (recovery epoch) | Fences job claims by configuration only | Set the epoch floor `HOMEREACH_RECOVERY_EPOCH` to the stored epoch first, or claims issued before a restore are accepted again |
| 0005 | `legal_hold` (introduced with the retention purge job) | There is no purge job and nothing reads holds | Nothing is purged while rolled back; do not run any other deletion by hand without checking `legal_hold` |
| 0006 | `audit_event.key_id` | Cannot verify records sealed by a named key | Keep every key that sealed records in the ring; verify the chain after (`runbooks/audit-integrity.md`) |
| 0007 | Subject register, break-glass grants, review attestations | No local suspension or break-glass enforcement: **a suspended person can sign in again** | List suspended subjects, disable each in the identity provider, then roll back. Review any open break-glass grants |
| 0008 | `rate_window` | Rate limits are per instance and reset on restart | Accept weaker limits, or add a limit at the edge |
| 0009 | `safety_alert` | **Missed check-outs are no longer recorded, shown or counted** | Tell the on-call supervisor and operations leader; they must watch visits another way until the newer release returns. Open alerts stay in the table and are not lost |
| 0010 | `access_subject.restore_requested_by` and `restore_requested_at` | One administrator restores a suspended person alone, in one step; a waiting request is ignored (the person stays suspended) | Tell the administrators that two-person restoring is off; decline or approve waiting requests first so none is left hanging |
| 0011 | Index `ix_audit_event_tenant_kind_actor` on `audit_event (tenant, kind, actor)` | Nothing is lost; the access review report reads grant uses more slowly (a scan of the whole chain) | None. The migration builds the index without blocking writes; if it was cancelled, check `pg_index.indisvalid` and run `alembic upgrade head` again (it drops an invalid leftover first) |
| 0012 | `access_subject`: `suspended_by_roles`, `suspend_confirmed_by`, `suspend_confirmed_at`; `access_attestation`: `countersign_required`, `attested_by_roles`, the countersigner, the digest they read, a withdrawal | **Two protections are lost.** (1) Nobody is asked to confirm a suspension, and one made while the old release runs is unconfirmed when the new one returns (it shows as pending or overdue until someone confirms it). (2) The old release treats **every** `access_attestation` row as a finished sign-off, including one still waiting for its second signature, so the access review reads as signed off before the second person has signed | Withdraw or countersign any waiting sign-off first (`POST .../attestations/{id}/withdraw` or `.../countersign`), so no half-signed row is left to be read as complete. Tell the privacy officer and tenant administrators that two-person sign-off and suspension confirmation are off |
| 0013 | `session_revocation` (back-channel logout) | Does not read the table. A session the provider has ended keeps working until the access token expires | Tell staff that ending a session at the provider no longer reaches the API until the token expires (at most the configured maximum, default one hour). The table can stay; the previous release ignores it |
| 0014 | `evidence_record`, `change_feed`, `analytical_fact`, `notice` | Does not read the tables. No versioned evidence, no analytical copy, and no stored notice delivery. The change feed stops where this release stopped | Tell the people who publish datasets that new changes are not copied until this release is back. The tables can stay; the previous release ignores them |
| 0015 | `outcome_record` | Does not read the table. A recorded outcome is invisible, so unknown is the only reading | Tell the reconciliation owner that recorded outcomes are not visible until this release is back. The table can stay; the previous release ignores it |
| 0016 | `appointment.travel_minutes` | Does not read the column. A visit booked by the previous release leaves it null, and a score for that visit is refused until travel minutes are recorded | Tell the people who score visits that a booking made on the previous release has no stored travel minutes. The column can stay; the previous release ignores it |
| 0017 | `appointment.clinician_on_site`, `offline_event` | **Two protections are lost.** (1) A clinician whose visit becomes disputed after check-in no longer raises a missed check-out alert and cannot check out. (2) Notes sent from a device are accepted and discarded again. Notes already stored stay in the table but nothing shows them | Tell the on-call supervisor to follow by phone every visit in `unresolved` that has a check-in, and tell clinicians to report notes by phone. The column and the table can stay; the previous release ignores them |
| 0018 | `appointment.awaiting_source_release` | **Cancellations stop reaching the source.** The previous release frees a cancelled visit's time at once and never sends `schedule.cancel_source` events, so the source can keep a booking we have cancelled and the time can be booked twice | Before rolling back, let the write-back job finish the pending `schedule.cancel_source` events, and cancel by hand at the source everything listed under "Cancelled visits still held at the source". While on the old release, cancel at the source by hand. The column can stay |

Data that must not be lost on rollback is anything in the tables above; they are never dropped by a rollback.

## After a rollback

Say so in `CHANGELOG.md` under **Unreleased** (what was rolled back, why, what precaution was taken), open an issue for the cause,
and re-run the container smoke test against what is now deployed.

## What this does not cover

Who may approve a release when there is a second maintainer, how releases are announced to users, and any regulatory change
control that applies once the system handles real patients. Those are decisions for the owner and compliance (GOV-4, GOV-9).
