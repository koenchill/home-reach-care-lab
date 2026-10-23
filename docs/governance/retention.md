# Retention, purge and local-data rules (Appendix A #24, #36)

Status: **draft.** Retention periods are legal/compliance decisions (H0.2, H0.3, Open). The owner recorded on 2026-10-23 that no
period is adopted (`owner-decisions.md`). This document lists **what** must have a period and what the code already does; it
deliberately invents no durations.

| Data | Where | Period | Owner | Code behaviour today |
| --- | --- | --- | --- | --- |
| Referral and scheduling records | database | _to be set_ | compliance | Row-level security per tenant. Closed referrals (with their appointments, verifications, scores, state history, source events) are purged only by the retention job (class `closed_referral`) |
| Audit chain | `audit_event` | _to be set (usually longest)_ | privacy/security | Hash-chained; never edited or deleted by the app |
| Access/disclosure log | `access_disclosure_log` | _to be set_ | privacy | Viewable per patient. Append-only; workspace reset keeps it |
| Idempotency receipts | database | _to be set (short)_ | platform | Keyed; replay returns the stored result. Purgeable by the retention job (class `idempotency_receipt`) |
| Score instances, display log | database | _to be set_ | applied scientist | Immutable; invalidated, not deleted. Score instances go only with their closed referral; the display log is never purged by the job |
| Experiment assignments and interventions | database | _to be set; follows ethics decision_ | statistician | Append-only. A referral with any experiment record is never purged by the job (`research_records`) |
| Downtime export / paper log | paper or file | _to be set (short)_ | operations | Not stored by the app; destroy after back-entry |
| Browser data | client | none | platform | Token in memory only; `no-store` on every response; storage APIs banned by lint |
| Offline data | client lease | lease length | clinical lead | Server side: whitelisted fields and expiring lease (`domain.offline`). Client side: the offline queue (`#/visits`) is in memory only and is emptied on sign-out, session expiry or a refused token; cached visits go at lease end, and unsent events are kept until sent. Nothing is written to browser storage. A store that survives a reload is not built and needs this table revisited first |
| Logs and telemetry | observability | _to be set_ | platform | Redaction tests; no identifiers in logs |

## Rules

- **Legal hold** overrides any purge. See *Retention job and legal holds* below.
- Purge is by tenant and record class, reviewed by a person, and verified by a count report. No silent deletion.
- Reset of a workspace (`POST /api/v1/workspace/reset`) is a **test/demo** operation. It is limited to the platform-admin
  role, audited, and **refused when `HOMEREACH_ENV=production`**. It deletes the tenant's referrals, scheduling and experiment
  records, but deliberately keeps the disclosure log, the score display log and the hash-chained audit chain (covered by tests).
- Backups follow the retention of their contents; a restore must not resurrect purged data without re-applying purges.
- Patient access, correction and deletion requests are handled by privacy staff using the disclosure log; engineering does not
  edit records directly.

## Retention job and legal holds

Built and tested, with a command line entry (`python -m homereach.retention`; dry run by default, `--execute` needs `--approval-ref`);
**not scheduled or enabled anywhere, and no period is set** (the periods are the compliance decision).

- **Periods:** `HOMEREACH_RETENTION_DAYS` is a JSON object such as `{"outbox_event": 30}`. There are no defaults. A class that is
  not listed is never purged. The valid classes are `idempotency_receipt`, `outbox_event` (done/dead only) and
  `closed_referral`. A malformed value stops the service at startup.
- **Dry run first:** the job (`job.purge`, machine-only, signed claim) counts and changes nothing by default. Executing needs
  an `approval_ref` naming the approval of the periods, which is written to the audit chain with the counts. The audit entry
  carries counts and reasons only, never identifiers.
- **Never purged by the job:** the audit chain, the access/disclosure log, the score display log, and referrals that have
  experiment assignments or interventions.
- **Legal holds** (privacy officer only): `POST /api/v1/legal-holds` places a hold for the whole tenant, one patient, or one
  referral, with an opaque matter reference (no free text or identifiers). `POST /api/v1/legal-holds/{id}/release` needs a release
  reference. Holds are never deleted. An active hold always wins, and the job reports how many records it kept and why.
- **Closed referral purge** removes the referral, its appointments, verifications, identity reviews, reconciliation findings,
  score instances, state history, and the source events for its source reference. Patient identity tokens are removed only if the
  patient has no other referral and no hold. A referral with an active appointment is kept.

## Follow-ups (not done)

- The periods themselves, and who approves them (H0.2, H0.3).
- Scheduling the job and running a first dry run in a real environment, reviewed by the privacy officer. The command exists
  (`python -m homereach.retention`, see `../runbooks/retention-purge.md`); a scheduler is the hosting platform's (H2.1).
- Decide whether erasure of the audit chain, the disclosure log and the score display log is ever allowed. The job deliberately never does it.
- Patient-requested deletion is a separate, human-led process; this job is age-based retention only.