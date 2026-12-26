# Retention, purge and local-data rules (Appendix A #24, #36)

Status: **working periods adopted; gates still open.** The periods below are the owner's working rule (`owner-decisions.md`).
H0.2 and H0.3 stay open: a state that requires longer than six years has not been chosen, and no compliance officer has signed.

| Data | Where | Period | Owner | Code behaviour today |
| --- | --- | --- | --- | --- |
| Referral and scheduling records | database | 2192 days after close | compliance | Row-level security per tenant. Closed and completed referrals, with everything listed under *Closed referral purge* below, are purged only by the retention job (class `closed_referral`) |
| Audit chain | `audit_event` | at least 2192 days, kept in practice | privacy/security | Hash-chained; never edited or deleted by the app |
| Access/disclosure log | `access_disclosure_log` | at least 2192 days, kept in practice | privacy | Written for each booking, cancellation and notice sent out (just before it is sent), each patient on a downtime export, and each record opened under emergency access. Viewable per patient on `#/disclosures`, which also lists what the log leaves out. The list is complete only when `next_cursor` is null. There is no patient directory. Entries are never deleted, and workspace reset keeps them; an identity link moves them to the reference that is kept. Kept long enough for the six-year accounting in 45 CFR 164.528; whether these events are the right ones for it is **not reviewed** by a privacy officer (H0.3) |
| Idempotency receipts | database | 30 days after the receipt expires | platform | Keyed; replay returns the stored result. Purgeable by the retention job (class `idempotency_receipt`) |
| Score instances, display log | database | instances with the referral; display log at least 2192 days | applied scientist | Immutable; invalidated, not deleted. Score instances go only with their closed referral; the display log is never purged by the job |
| Experiment assignments and interventions | database | not set; ethics decision (H6.1) | statistician | Append-only. A referral with any experiment record is never purged by the job (`research_records`) |
| Downtime export / paper log | paper or file | 30 days after back-entry | operations | Not stored by the app; destroy after back-entry |
| Browser data | client | none | platform | Token in memory only; `no-store` on every response; storage APIs banned by lint |
| Offline data | client lease | lease length | clinical lead | Server side: whitelisted fields and expiring lease (`domain.offline`). Client side: the offline queue (`#/visits`) is in memory only and is emptied on sign-out, session expiry or a refused token; cached visits go at lease end, and unsent events are kept until sent. Nothing is written to browser storage. A store that survives a reload is not built and needs this table revisited first |
| Notes and check-ins sent from a device | `offline_event` | with the referral | clinical lead | Stored once per event, shown on the referral page (`GET /visits/{id}/notes`). A note is free text and may contain patient information |
| Logs and telemetry | observability | 366 days if redacted; 2192 days if an identifier is found | platform | Redaction tests; no identifiers in logs |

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
**not scheduled**. The working periods apply when `HOMEREACH_RETENTION_DAYS` is unset.

- **Periods:** `HOMEREACH_RETENTION_DAYS` is a JSON object. Unset means `{"closed_referral":2192,"idempotency_receipt":30,"outbox_event":90}`.
  An empty value configures nothing, and execute is then refused. A class that is not listed is never purged. The valid classes are
  `idempotency_receipt`, `outbox_event` (done/dead only) and `closed_referral`. A malformed value stops the service at startup.
- **Dry run first:** the job (`job.purge`, machine-only, signed claim) counts and changes nothing by default. Executing needs
  an `approval_ref` naming the approval of the periods, which is written to the audit chain with the counts. The audit entry
  carries counts and reasons only, never identifiers.
- **Never purged by the job:** the audit chain, the access/disclosure log, the score display log, and referrals that have
  experiment assignments or interventions.
- **Legal holds** (privacy officer only): the staff page `#/legal-holds`, or `POST /api/v1/legal-holds`, places a hold for the whole tenant, one patient, or one
  referral, with an opaque matter reference (no free text or identifiers). Releasing it (`POST /api/v1/legal-holds/{id}/release`, or the form on that page) needs a release
  reference. Holds are never deleted. An active hold always wins, and the job reports how many records it kept and why. A patient or referral hold also keeps the receipts and outbox events that name a held referral or one of its visits. When an identity review links two records of one patient, a patient hold moves to the reference that is kept, and the audit chain records how many holds and disclosure entries moved. The page shows what the API returns and does not show the rationale again.
- **Closed referral purge** covers referrals that were closed **or completed** longer ago than the period. It removes the referral, its
  appointments, verifications, identity reviews, reconciliation findings, score instances, state history, evidence, notices, outcomes,
  lone-worker alerts, device notes, change feed and analytical copies, and the source events for its source reference. Using the closed
  period for completed referrals is a working choice that a compliance officer has not reviewed (H0.2). Patient identity tokens are removed only if the
  patient has no other referral and no hold. A referral with an active appointment, or
  one whose cancelled visit the source may still hold, is kept.

## Follow-ups (not done)

- A state that requires longer than 2192 days, and a compliance signature (H0.2, H0.3). The working periods stand until then.
- Scheduling the job and running a first dry run in a real environment, reviewed by the privacy officer. The command exists
  (`python -m homereach.retention`, see `../runbooks/retention-purge.md`); a scheduler is the hosting platform's (H2.1).
- Decide whether erasure of the audit chain, the disclosure log and the score display log is ever allowed. The job deliberately never does it.
- Patient-requested deletion is a separate, human-led process; this job is age-based retention only.