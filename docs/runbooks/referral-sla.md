# Runbook: a referral has reached the timer for its state

Status: **draft, unapproved.** Owner: operations leader (backup: scheduling on-call). SLI `referral_past_sla`, alert
`ReferralPastSla` (a ticket, after an hour above zero).

The timers are the ones already in `homereach.domain.readiness.STATE_SLA`. This ticket does not add a timer and it is not a legal
deadline. A privacy officer has not reviewed them. The workspace summary field `stale_holds` is the same set of referrals, despite
that name: every open state that has a timer, not only holds.

| State | Timer |
| --- | --- |
| `received` | 4 hours |
| `validation_pending` | 2 days |
| `needs_clinical_review` | 1 day |
| `on_hold` | 7 days |
| `ready` | 5 days |
| `scheduled` | 14 days |

A referral is counted when it reaches the timer (`state_entered_at` at or before now minus the timer), which is the same moment the
workspace lists it. One still inside its timer is not counted. A state with no timer, including `closed` and `completed`, is not counted.

## Steps

1. Open the workspace. The summary names the referrals. Work the one that has been past its timer the longest.
2. Move it on: finish the verification, the clinical review, the hold, or the booking. Do not change the timer to clear the ticket.
3. If many are past at once, that is a staffing or intake question, not a reason to delete referrals.

Nobody is paged until the alert manager is wired (H2.1).
