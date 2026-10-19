# Runbook: missed safety check-in (lone worker)

Status: **draft, unapproved.** Owner: clinical lead and operations leader (H4.1). The software records and escalates; it does
not decide that anyone is safe. Local emergency policy and law take precedence over this document.

## Rule of the system

A missed check-in is **never** closed by silence or by another automated message. It stays open until a named human records an
outcome (`homereach.domain.safety`, `homereach.domain.notifications`). Escalation steps are time-boxed and each step must be
acknowledged by a person.

## Procedure

1. Check-in overdue: the on-duty coordinator tries the clinician by phone using the number in the downtime export (not by chat).
2. No answer within the policy window: try the clinician's emergency contact and the last known visit location contact.
3. Still no contact: escalate to the operations leader. If there is any indication of danger, call emergency services first and
   ask questions afterwards.
4. Record the outcome (safe, unreachable-escalated, emergency-called) with time and person. This closes the item.
5. Hold and reschedule that clinician's remaining visits; do not auto-assign them elsewhere without coordinator review.

## Parameters the owner must set (not decided by engineering)

Check-in grace period, number of attempts, contact order, who may close, and after-hours coverage.

## Drill record (to complete)

**Empty: H4.1 is Open.**
