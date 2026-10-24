# Runbook: a suspension nobody has confirmed, and a sign-off waiting for its second signature

Status: **draft, unapproved.** Owner: privacy officer (backup: tenant administrator). Design and limits:
`../governance/access-governance.md`. SLI `suspension_unconfirmed_overdue`: suspensions that nobody in the other access role confirmed
within 72 hours, target 0. Alert: `SuspensionUnconfirmed` (ticket, after an hour).

## What dual control is here

- **Suspending someone takes effect at once**, by one access administrator, because speed protects people. A person in the **other**
  access role (a privacy officer if a tenant administrator suspended, and the reverse) then **confirms** it, within 72 hours
  (`POST /api/v1/access/subjects/{subject}/suspend/confirm`). It is never the person who suspended. If the suspender held both roles
  (or the record is from before roles were kept), any different access administrator confirms.
- **Signing off the access review takes two signatures**: one access administrator signs the report they read
  (`POST /api/v1/access/attestations`), and a person in the other role, who is not the first signer, signs the report *they* read
  (`POST /api/v1/access/attestations/{id}/countersign`) within 7 days. Only then does the review count as signed off. Either can
  withdraw a waiting sign-off (`.../withdraw`).
- Each confirming person must state that they are a different person from the one who started it (`confirm_distinct_person`). The
  statement is recorded in the audit chain. **The service cannot tell whether two accounts belong to one human**; the statement and the
  review of who holds which role are the controls.

## When a suspension is overdue (alert `SuspensionUnconfirmed`)

1. Open the access review report. The person shows `suspension_confirmation: "overdue"`, with who suspended and when. The totals and
   the sign-off are affected too: **a sign-off, first or second, is refused while any suspension is overdue.**
2. Find out why. The reason is kept on the register row and is not in the report, so ask the person who suspended (`suspended_by`).
   Agree or not?
3. **Agree:** a person in the other role confirms. A late confirmation is allowed and is recorded as late.
4. **Disagree:** do not confirm. The suspension still holds, so the person stays denied. Use the restore steps (one administrator asks,
   a different one approves) to let them back in. Leaving it unconfirmed keeps the alert and the blocked sign-off, which is the point.
5. **Nobody in the other role exists** (no second administrator, or only one role is staffed): this is a staffing gap, not a software
   fault. A tenant needs people in both `tenant_admin` and `privacy_officer`, or a suspension made by one of them cannot be confirmed.
   Raise it with the privacy officer; the control cannot be met by the application alone.

## When a sign-off is waiting

The report shows `attestation.pending` with who signed, until when, and which role is needed. After 7 days it lapses and is shown as
expired; start again. A second signer who disagrees withdraws it. A lapsed sign-off raises `CountersignLapsed` (a ticket). The 7 days
are the existing working rule. A sign-off still inside that window is not counted, and neither is one that was countersigned or withdrawn.

## Not covered

Nothing notifies a person in real time: the alert is the notification, so it works only once alert routing exists (H2.1). A suspension
does not reach the identity provider; remove or disable the person there too (`../governance/access-governance.md`).
