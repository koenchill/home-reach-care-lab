# Decisions recorded on 2026-10-23

The repository owner asked for the decisions that were waiting on a person. There is no separate security lead, privacy officer,
platform operator or compliance officer in this repository. What follows is the owner's decision for the synthetic prototype. It does
not close any gate in `../human-gates.md`, and it does not make any version of this system approved for real patients. A gate closes
only when the accountable role named there signs it.

## Decided

### The audit chain stays one chain, locked for the whole request (ADR-0008, option A)

Accepted. The measured ceiling on one laptop is above a small pilot, and no production load has been agreed, so changing what the
chain proves is not justified. **Adding API instances does not add capacity for audited requests**; capacity planning has to say so
(OPS-8, OPS-10).

Reopen the paper if either of these happens: the agreed load (H0.8, still unset) is more than half of the ceiling measured on the
target database, or the `AuditChainLockBusy` alert fires (`homereach_audit_chain_lock_timeouts_total`, a `503` because the chain lock
waited past 3 seconds). If it is reopened, the next design to measure is appending the record just before the commit (option B). One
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

## Not decided, and not invented

These were waiting on a person too. Making up an answer would be worse than leaving them open.

- **Retention periods.** No duration is adopted. Setting one is a compliance decision (H0.2, H0.3). The retention job still refuses to
  execute when `HOMEREACH_RETENTION_DAYS` is empty.
- **Hosting.** No provider, region or account is chosen (H2.1). Nothing here is a reason to write infrastructure.
- **Identity provider.** No live provider is chosen (H2.1). Sign-in stays the mock provider and the development token. ADR-0004 is
  unchanged.
- **Agreed load, RPO and RTO.** No number is adopted (H0.8). The laptop measurements are not a capacity acceptance and are not a basis
  for sizing a deployment.
- **Who holds the two access roles.** No person is named. The software needs both `tenant_admin` and `privacy_officer`, and two
  different people for a restore. Appointing them is staffing.
- **A release.** No tag is cut, and `main` is not moved by this record.
