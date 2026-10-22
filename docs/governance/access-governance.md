# Access governance (ID-4)

Status: **built and tested; draft, unapproved.** Owner: privacy officer, with the tenant administrator. Runbook: `../runbooks/break-glass.md`.

## What is owned where

| Concern | Owner |
|---|---|
| Who a person is, and which roles they hold | The identity provider (ID-1). Roles arrive in the token. |
| What each role may do | The policy matrix (`policy/matrix.py`), reviewed with the roadmap. |
| What the application observed, a local deny switch, emergency access, and the evidence for a periodic review | This feature (`persistence/access.py`, `api/access_routes.py`). |

The application does not manage identities. It cannot add or remove a role in the identity provider.

## The pieces

**Register.** Each authenticated human request records the subject for its tenant: roles, first seen, last seen. First sighting and any
change of roles are written to the audit chain (kind `auth`). "Last seen" is written at most every 15 minutes so the register does
not turn every read into a write.

**Tenant administrator.** The `tenant_admin` role (and the privacy officer) can read the review report, suspend and restore subjects,
end any break-glass grant, review grants and sign off the report. A tenant administrator has no clinical or scheduling access by that
role.

**Suspend and restore.** A suspended subject is refused at once on their next request (the same response as a revoked session),
without waiting for the token to expire. It also ends any break-glass grant they hold. Nobody can suspend themselves. Suspension is a
**local deny only**: it must also be done in the identity provider, or the person keeps access elsewhere and returns when restored.
Suspending takes one administrator, because speed protects people. **Restoring takes two:** one access administrator asks
(`POST .../restore`, which changes nothing for the person), and a *different* one approves (`POST .../restore/approve`). Either can
withdraw or decline a waiting request (`.../restore/cancel`). A request that nobody approves within 7 days lapses and is shown as not
waiting. Asking, approving and cancelling are each in the audit chain; approval records who asked.

**Break-glass.** A person in a role that may take it (coordinator, scheduler, clinical reviewer, field clinician, on-call supervisor,
operations leader) states a reason (10 to 300 characters) and a duration (5 to 240 minutes). The grant gives their token the roles
named for the purpose, **only for actions the policy matrix flags for emergency use**. One grant is active at a time per person, at
most three per person per day, and a grant is per tenant. Each use is written to the audit chain as kind `emergency_access`
(result `allow:emergency`) with the grant id. Privileged roles (tenant administrator, platform administrator, privacy officer,
auditor, model approver, reconciliation owner) cannot be obtained this way.

**Review.** After a grant ends, someone **other than the holder**, who is an access administrator, records `appropriate` or
`inappropriate` (a comment is required for the latter) within 72 hours. States: open (running), pending, overdue, reviewed. Overdue
grants are counted by `homereach_break_glass_reviews_overdue` and alert `BreakGlassReviewOverdue`.

**Periodic review.** `GET /api/v1/access/review-report` lists every subject (roles, first and last seen, flags for dormant over 90
days, privileged, suspended), every break-glass grant (reason, window, uses with audit sequence numbers, review state) and totals.
`POST /api/v1/access/attestations` signs off a report **by its digest**; if the report changed since it was read, the sign-off is
refused, and it is refused while any review is overdue. The attestation is audited. The expected cadence is every 90 days.

## Acceptance

"Break-glass appears in the audit chain and in a review report" is tested in `tests/test_access_governance.py`: the grant, each use and
the review are found in the chain by sequence number, the chain verifies, and the report links to the same records. It is repeated on
PostgreSQL with forced row-level security on the new tables in `tests/test_postgres.py`.

## Free text and the audit chain

Reasons and comments are kept on the rows, never in the audit chain. The chain cannot be corrected, so only ids, actions and outcomes go
in it. The API guard also rejects free-text keys such as `note`, which is why the request fields are called `reason` and `comment`.
Staff must still be told not to put patient details in them; the guard cannot recognise those.

## Limits, stated plainly

- **Roles live in the identity provider.** The register is what the application saw, not the directory. A subject who never signed in is
  not in it; a person removed from the directory stays listed until the report is read.
- **Suspension does not reach the identity provider.** Both steps are needed.
- **Dual control covers restoring only.** One access administrator can still suspend and attest alone. Separation also exists between
  the person who used a grant and the person who reviews it. **A tenant needs at least two people holding `tenant_admin` or
  `privacy_officer`**, or nobody can restore a suspended person through the application (the identity provider and the database remain
  as the way out). Two accounts held by one person defeat the control, and nothing here can tell.
- **Few actions are reachable by break-glass.** Today only reading a referral or its appointment; acknowledging a safety alert is flagged
  but has no API route. This is deliberate: emergency access to booking or changing records is not offered.
- **Alerts are the only notification.** Nothing contacts a person in real time until alert routing exists (H2.1, H0.8).
- **The screens are thin.** The web workspace has an Access review page (`#/access`: people, suspend and restore, grants with their uses,
  end and review, sign-off by digest) and an Emergency access page (`#/emergency-access`). They show what the API returns and the
  API's refusals in words; the browser cannot read roles from the token, so both links are shown to everyone and the API decides.
  There is no screen for the access matrix, for reading the audit chain, or for filtering and exporting the report.
- **First-request race.** Two first-ever requests from one subject at the same moment can collide on the register; the loser receives a
  409 and retries.
- **Metrics are per process**, like the rest of observability (see `../observability.md`).
- **Reviewers are named by role, not by rota.** Who is the privacy officer and the backup is a human decision (H0.8).
