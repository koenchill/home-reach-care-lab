# Decisions recorded on 2026-10-23

The repository owner asked for the decisions that were waiting on a person. There is no separate security lead, privacy officer,
platform operator or compliance officer in this repository. What follows is the owner's decision for the synthetic prototype. It does
not close any gate in `../human-gates.md`, and it does not make any version of this system approved for real patients. A gate closes
only when the accountable role named there signs it.

## Decided

### The audit chain stays one chain, locked for the whole request (ADR-0008, option A)

Accepted. The measured ceiling on one laptop is above the pilot cap recorded below, so changing what the chain proves is not
justified. **Adding API instances does not add capacity for audited requests**; capacity planning has to say so (OPS-8, OPS-10).

Reopen the paper if either of these happens: the agreed load is more than half of the ceiling measured on the target database, or
the `AuditChainLockBusy` alert fires (`homereach_audit_chain_lock_timeouts_total`, a `503` because the chain lock waited past 3
seconds). The pilot cap below is 10 requests per second, which is half of the only mixed pass on one laptop (20), not more than
half, and the target database has not been measured. If the paper is reopened, the next design to measure is appending the record
just before the commit (option B). One
chain per tenant (C) and batch sealing (D) wait until B has been measured and is not enough.

Two questions the paper left to this decision:

- **"The record is in the chain before the response" stays a hard requirement.** Batch sealing (D) is out.
- **A timestamp that is the decision time, and so does not always rise with the sequence number, is not accepted.** It does not arise
  while A stands. If B is reopened, that question has to be answered before B is merged: either keep the decision time and say so in
  the runbook, or add a separate chained-at field. The deferred-append prototype stays off `dev`.

No code change follows from this.

### Restoring a suspended person stays any different access administrator

Not the other role. Restore is how a suspension is undone, including one the other role has not confirmed. Requiring the other role
could leave a person suspended when that role has nobody available. Confirming a suspension and countersigning an access review stay
"the other role" (migration 0012). Two people are still required.

### The 72-hour and 7-day clocks stand

A suspension is confirmed within 72 hours, the same window already used for reviewing a break-glass grant. A sign-off is countersigned
within 7 days, the same window a restore request already lasts. A privacy officer has not reviewed these. They are the working rule
until that review changes them; the code constants are what the service enforces.

### The workspace page stays 50 rows, with a ceiling of 200

Kept. Nobody has a real queue size to check them against, so changing them would be a guess. Revisit when a real queue and the way
coordinators work are known (H0.8). `HOMEREACH_WORKSPACE_PAGE_SIZE` and `HOMEREACH_WORKSPACE_PAGE_MAX` are unchanged.

## Working rules adopted the same day, from the federal healthcare floors

These are the owner's working rules for the synthetic prototype. They cite the regulation that sets a floor. They do not close
H0.2, H0.3, H0.8, H2.1 or H2.2. No business associate agreement is signed, no cloud account exists, no live directory is connected,
and no version of this system is approved for real patients.

### Retention periods

`HOMEREACH_RETENTION_DAYS` unset means these periods. Setting the variable to empty still configures nothing, and the job then
refuses to execute.

| Class | Days | Why |
| --- | --- | --- |
| `closed_referral` | 2192 | Six years, plus two days so a span with two 29 Februaries is not purged early. This meets 42 CFR 484.110(c)(1) (home-health clinical records kept five years after discharge, unless state law is longer) and 45 CFR 164.530(j)(2) (privacy documentation kept six years). The clock in the job is days after the referral closes. |
| `idempotency_receipt` | 30 | Days after the receipt's own expiry. The receipt is a copy of an API response. The referral is the record that stays six years. Disposal of the copy follows 45 CFR 164.530(c). |
| `outbox_event` | 90 | Done or dead events only. The payload is ids and versions, not the clinical record. |

The audit chain, the access/disclosure log and the score display log stay at least 2192 days, and the job still never deletes them.
The disclosure log has to cover the six years in 45 CFR 164.528. Keeping the rows is how that is met. Experiment records stay
until the ethics decision (H6.1). A paper downtime log is destroyed 30 days after it has been entered back. Redacted logs and
telemetry are kept 366 days; a log that is found to contain an identifier follows the 2192-day floor.

A state that requires longer than six years after close is still H0.2. The service refuses a `closed_referral` period longer than 2192 days while that decision is unset.
An execution uses `--approval-ref owner-decisions-2026-10-23`. Nothing here has been executed against a database.

### Hosting

Microsoft Azure. The primary region is East US (Virginia, `eastus`). The recovery copy is West US (California, `westus`), which is
East US's paired region. The database is Azure Database for PostgreSQL. The API and workers are containers in the same
subscription. Logs and metrics are Azure Monitor in East US, because they have to stay with the subscription. No separate evidence
store: the API still rejects file uploads. No messaging provider and no model or OCR provider.

Microsoft offers a HIPAA business associate agreement for in-scope Azure services. **This project has not signed one, and no Azure
subscription exists.** Protected data must not be sent there. H2.1 stays open. H0.3 is complete for the incident response
owner and does not sign this agreement. The register is `subprocessors.md`.

### Identity provider

Microsoft Entra ID, under that same unsigned Microsoft agreement. Production tokens are OpenID Connect from
`https://login.microsoftonline.com/{tenant-id}/v2.0`, with signing keys at
`https://login.microsoftonline.com/{tenant-id}/discovery/v2.0/keys`. App role values are the internal role names
(`domain/roles.py`, `standard_oidc_role_map`); `system` is not one of them. The token has to carry `amr` containing `mfa`, a
refresh token (`offline_access`), and the tenant claim. **No tenant id exists.** Local sign-in stays the mock provider and the
development token. H2.1 stays open.

### Agreed load, RPO and RTO

The pilot cap is **10 requests per second**, with bookings at most a fifth of that, **25 concurrent staff**, and a soak of **60
minutes**. Ten per second is half of the only mixed pass on one laptop (20). It does not reopen the audit-chain paper, and it is
not a capacity acceptance of those laptop numbers. A run on the target database is still H0.8.

**RPO is 1 hour. RTO is 4 hours.** 45 CFR 164.308(a)(7) requires a data backup plan, a disaster recovery plan, an emergency mode
operation plan, and periodic testing. It does not set the hours. These hours are for a scheduling aid that is not the record of
clinical care and not the authoritative scheduler. Backups run at least hourly, are kept at least as long as the records they
contain, and a restore re-applies purges. A restore drill is at least annual. No drill has met these numbers. H2.2 stays open.

### Who holds the two access roles

Two different subjects, one role each. Subject ids, not real people. The privacy official (45 CFR 164.530(a)(1)) is `priv-1`,
role `privacy_officer`, backup `priv-2`. The security official (45 CFR 164.308(a)(2)) is `tadm-1`, role `tenant_admin`, backup
`tadm-2`. A person who holds both roles, or two accounts held by one person, still defeats the control. A live directory that
actually contains these subjects is H2.1.

### Incident response owner

On 2026-10-28 Ezra Enchill, percythedragonslayer@gmail.com, was recorded as the incident response owner. This is the person
who leads a suspected exposure. It does not name the privacy officer. `priv-1` remains a synthetic subject id. H0.3 is complete
as of that date. The signature does not sign an agreement, create an account, or select a source partner.

### Breach notification clocks

These are the federal floors in the Breach Notification Rule. A privacy officer has not reviewed them. The privacy officer is not named.
The incident response owner is Ezra Enchill, recorded 2026-10-28 in the section above. H0.3 is complete. A state or a contract can
require notice sooner. The service does not send notices. This project is not a covered entity or a business associate, and it holds
no protected data. No notice has been sent.

| Notice | Clock | Rule |
| --- | --- | --- |
| Individuals | Without unreasonable delay, and no later than 60 calendar days after discovery | 45 CFR 164.404 |
| Media | If more than 500 residents of one state or jurisdiction are affected, without unreasonable delay and no later than 60 calendar days after discovery | 45 CFR 164.406 |
| Secretary of HHS, 500 or more individuals | At the same time as the notice to individuals (itself no later than 60 calendar days after discovery) | 45 CFR 164.408(b) |
| Secretary of HHS, fewer than 500 individuals | No later than 60 calendar days after the end of the calendar year in which the breach was discovered | 45 CFR 164.408(c) |
| Business associate to the covered entity | No later than 60 calendar days after discovery of the breach | 45 CFR 164.410 |
| Law-enforcement delay | Notice waits for the time a law-enforcement official says an investigation would be impeded | 45 CFR 164.412 |

The runbook is `runbooks/breach-response.md`.

### A release

No tag is cut, and `main` is not moved by this record.
