# Runbook: break-glass (emergency access) and its review

Status: **draft, unapproved.** Owner: privacy officer (backup: tenant administrator). Design and limits:
`../governance/access-governance.md`. SLI `break_glass_review_overdue`: grants not reviewed within 72 hours of ending, target 0.
Alerts: `BreakGlassUsed` (a grant was taken: look at it today) and `BreakGlassReviewOverdue` (a review is late).

## What break-glass is here

A person whose role is not enough takes access for up to four hours, with a stated reason. It applies **only** to the actions the
policy matrix flags for emergency use: reading a referral or its appointment, and acknowledging a safety alert (the latter has no API
route yet, so today only reads are reachable). Nothing else. Every use is written
to the audit chain as kind `emergency_access`, tied to the grant. Someone other than the person who used it must review it.

## When a grant is taken (alert `BreakGlassUsed`)

1. Open the access review report (`GET /api/v1/access/review-report`). Find the grant: who, which roles, the reason, how long.
2. Does the reason make sense for the person and the hour? Is a colleague who has normal access available? You do not need to wait
   for the grant to end to ask the person.
3. Concerned that it is not an emergency? End it: `POST /api/v1/access/break-glass/{id}/end`. Ending is not a finding; the review is. (The workspace has the same steps: **Emergency access** to take or end your own, **Access review** to end, review and sign off.)

## Reviewing (within 72 hours of the grant ending)

1. In the report, read the grant's `uses`: each has an `audit_seq`, so you can find the same record in the audit chain and check the
   report against it. A grant with `use_count` 0 that was never needed is still reviewed, but is usually appropriate.
2. Decide: `POST /api/v1/access/break-glass/{id}/review` with `appropriate`, or `inappropriate` and a comment saying why (required).
3. You cannot review your own use. If the only available reviewer used it, another access administrator must review it.
4. **Inappropriate** is a privacy event, not only a note: open `breach-response.md`, decide whether the person's access should change
   (suspend them here, and in the identity provider), and record the outcome with the privacy officer.

## When a review is overdue (alert `BreakGlassReviewOverdue`)

The overdue grants show as `overdue` in the report. Review them. The periodic sign-off (`POST /api/v1/access/attestations`) is refused
while any review is overdue, so this blocks the quarterly access review as well.

## Not covered

Nothing notifies a person in real time: the alert is the notification, so it only works once alert routing exists (H2.1). Until then, the
privacy officer must read the report on a schedule. Break-glass cannot book, cancel, verify or change anything; if an emergency needs
that, it is a decision for the on-call supervisor under `downtime.md` or `lone-worker.md`.
