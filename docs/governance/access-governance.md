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
Suspending takes one administrator and takes effect at once, because speed protects people; **a person in the other access role must
then confirm it** (see "Dual control" below). **Restoring takes two:** one access administrator asks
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
refused, and it is refused while any review or suspension confirmation is overdue. It is the **first of two signatures** (below). The
attestation is audited. The expected cadence is every 90 days.

**Dual control.** Two actions need a second person, and "second person" means **someone in the other access role**: a tenant
administrator's action is finished by a privacy officer and the other way round. The 72-hour and 7-day windows below are the owner's
working rule (`owner-decisions.md`); a privacy officer has not reviewed them, and who holds each role is still unset (H0.8).

- *Suspension.* It takes effect immediately. Within **72 hours** a person in the other role, who is not the suspender, confirms it
  (`POST .../subjects/{subject}/suspend/confirm`). An unconfirmed suspension past 72 hours is **overdue**: it is flagged in the report
  (`suspension_confirmation`, totals), counted by `homereach_suspensions_unconfirmed_overdue` (SLI `suspension_unconfirmed_overdue`,
  alert `SuspensionUnconfirmed`) and **blocks both signatures of the access review**. A late confirmation is allowed and recorded as
  late. There is no "reject" step: to disagree, restore the person through the two-person restore, which already exists.
- *Access review sign-off.* The first signer signs the digest of the report they read. A person in the other role, who is not the first
  signer, reads the report and **countersigns the digest of the report they read** within **7 days**
  (`POST .../attestations/{id}/countersign`). Only then does the review count as signed off (`last_attested_at`, `overdue`); a waiting
  sign-off does not. The two may have read slightly different reports (the register moves); both digests are kept and `same_report`
  says whether they matched. Either administrator can withdraw a waiting sign-off; one that nobody countersigns lapses after 7 days.
  Only one sign-off can wait at a time. Sign-offs made before this existed keep counting as they did, with one signature.
- If the first person holds **both** roles (or the record predates roles being kept), no "other role" exists and any different access
  administrator qualifies. The person doing the second step must tick a statement that they are a different person from the first (an
  API field, `confirm_distinct_person`, required to be true), and it is written to the audit chain.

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
- **Dual control covers restoring, confirming a suspension and signing off the review.** Suspending is still immediate and by one
  person, by design; the second person comes after, not before. Restoring takes a different administrator **of either role**, not the
  other role. That is deliberate (`owner-decisions.md`): restore is how a suspension is undone, so it stays available when the other
  role has nobody free. Separation
  also exists between the person who used a grant and the person who reviews it. **A tenant needs people in both roles**
  (`tenant_admin` and `privacy_officer`, and at least two people for restoring), or a suspension made by one role cannot be confirmed,
  a sign-off cannot be countersigned, and the alert and the blocked sign-off say so (the identity provider and the database remain as the
  way out). **Two accounts held by one person defeat the control, and nothing here can tell**: the second person states that they are a
  different one, the statement is in the audit chain, and the periodic review of who holds which role is the other control.
- **The countersigner signs what they read, not what the first signer read.** The register changes between two reads; both digests are
  kept, but nobody can reconstruct the first report afterwards from the digest alone (it was not stored before, either).
- **Rolling back loses part of this.** The previous release never asks for confirmation and counts a waiting sign-off as finished
  (`releases.md`, migration 0012).
- **Few actions are reachable by break-glass.** Today only reading a referral or its appointment; acknowledging a safety alert is flagged
  but has no API route. This is deliberate: emergency access to booking or changing records is not offered.
- **Alerts are the only notification.** Nothing contacts a person in real time until alert routing exists (H2.1, H0.8).
- **The screens are thin.** The web workspace has an Access review page (`#/access`: people, suspend and restore, grants with their uses,
  end and review, sign-off by digest) and an Emergency access page (`#/emergency-access`). They show what the API returns and the
  API's refusals in words; the browser cannot read roles from the token, so both links are shown to everyone and the API decides.
  There is a read-only screen for the access matrix (`#/access-matrix`). It shows the rules and does not change anyone's access.
  There is a read-only screen for the audit chain (`#/audit`). It does not show a record's details. The list is complete only when there is no further page.
  `#/access` can show a window of 1 to 366 days and download the report on the page. The file is that report. It is not a notice.
- **First-request race.** Two first-ever requests from one subject at the same moment can collide on the register; the loser receives a
  409 and retries.
- **Metrics are per process**, like the rest of observability (see `../observability.md`).
- **The synthetic office holders are named.** Privacy official `priv-1` (backup `priv-2`), security official `tadm-1` (backup
  `tadm-2`), one role each (`owner-decisions.md`, `domain/roles.py`). They are subject ids, not real people. A directory that
  contains them is H2.1.
