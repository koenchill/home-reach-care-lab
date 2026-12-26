# Runbook: missed safety check-in (lone worker)

Status: **draft, unapproved.** Owner: clinical lead and operations leader (H4.1). The software records and escalates; it does
not decide that anyone is safe. Local emergency policy and law take precedence over this document.

## Rule of the system

A missed check-in is **never** closed by silence or by another automated message. It stays open until a named human records an
outcome (`homereach.domain.safety`, `homereach.domain.notifications`). Escalation steps are time-boxed and each step must be
acknowledged by a person.

## What the software does today

- A clinician who checked in is on site until they check out (`appointment.clinician_on_site`), **whatever happens to the booking in
  between**. A source change that moves the visit to `unresolved`, or an owner who cancels it, does not stop the alert. The clinician can
  still check out of a disputed visit; the dispute stays open for its owner.
- A clinician still on site past the visit's planned end plus the grace period gets one alert record (`GET /api/v1/safety/alerts` records any
  that are due when someone with `safety.read` looks; `homereach_safety_alerts_overdue` counts them even if nobody looks).
- The list shows, for each alert: appointment and clinician ids, planned end, the location reference given at check-in, minutes open and
  who should be responding now (on-call supervisor, then the operations leader, then the welfare-check protocol).
- `POST /api/v1/safety/alerts/{id}/acknowledge` says a named person has taken it; the first acknowledgement stands. `POST .../close`
  records one of three outcomes (`safe`, `unreachable_escalated`, `emergency_called`) with an optional comment, and cannot be changed.
  Each step is in the audit chain (the comment is not).
- A late check-out does **not** close an alert. Only a person recording an outcome does.
- **It does not call, message or page anyone.** Until an on-call arrangement and a paging route exist (H4.1, H2.1), someone must be
  looking at the list, or the `MissedCheckoutUnacknowledged` alert must reach a person.
- The screen is `#/safety` ("Safety alerts"). It refreshes every 30 seconds while open, and says so when it could not refresh or the
  device is offline, because an out-of-date list must not look current. On every other page a red strip shows how many alerts are open
  and how many nobody has acknowledged, with a link, for anyone allowed to see alerts (everyone else gets one refusal and sees nothing). If a
  responder's list cannot be refreshed the strip says so; **no strip is not proof of no alert** when the application is closed, the device
  is asleep or the person is signed out, because nothing is pushed to the device. Having the application open also records any alert that
  has become due. Neither screen has had a usability review with real supervisors.
- The clocks (grace 15 minutes, 10 to the primary, 10 to the backup) are proposals. The clinical lead and operations leader set them.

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
