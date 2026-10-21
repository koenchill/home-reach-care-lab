# Retention, purge and local-data rules (Appendix A #24, #36)

Status: **draft.** Retention periods are legal/compliance decisions (H0.2, H0.3, Open). This document lists **what** must have a
period and what the code already does; it deliberately invents no durations.

| Data | Where | Period | Owner | Code behaviour today |
| --- | --- | --- | --- | --- |
| Referral and scheduling records | database | _to be set_ | compliance | Row-level security per tenant; no hard-delete API |
| Audit chain | `audit_event` | _to be set (usually longest)_ | privacy/security | Hash-chained; never edited or deleted by the app |
| Access/disclosure log | `access_disclosure_log` | _to be set_ | privacy | Viewable per patient. Append-only; workspace reset keeps it |
| Idempotency receipts | database | _to be set (short)_ | platform | Keyed; replay returns the stored result |
| Score instances, display log | database | _to be set_ | applied scientist | Immutable; invalidated, not deleted |
| Experiment assignments and interventions | database | _to be set; follows ethics decision_ | statistician | Append-only |
| Downtime export / paper log | paper or file | _to be set (short)_ | operations | Not stored by the app; destroy after back-entry |
| Browser data | client | none | platform | Token in memory only; `no-store` on every response; storage APIs banned by lint |
| Offline data | client lease | lease length | clinical lead | Server side: whitelisted fields and expiring lease (`domain.offline`). Client-side purge on expiry/sign-out is not built: the UI keeps nothing offline yet |
| Logs and telemetry | observability | _to be set_ | platform | Redaction tests; no identifiers in logs |

## Rules

- **Legal hold** overrides any purge. A purge job, when built, must check holds and write an audit entry.
- Purge is by tenant and record class, reviewed by a person, and verified by a count report. No silent deletion.
- Reset of a workspace (`POST /api/v1/workspace/reset`) is a **test/demo** operation. It is limited to the platform-admin
  role, audited, and **refused when `HOMEREACH_ENV=production`**. It deletes the tenant's referrals, scheduling and experiment
  records, but deliberately keeps the disclosure log, the score display log and the hash-chained audit chain (covered by tests).
- Backups follow the retention of their contents; a restore must not resurrect purged data without re-applying purges.
- Patient access, correction and deletion requests are handled by privacy staff using the disclosure log; engineering does not
  edit records directly.

## Follow-ups (not done)

A purge/retention job and a legal-hold flag are not implemented. They are planned work that needs the periods above first.
