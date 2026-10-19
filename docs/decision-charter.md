# Decision charter (template - requires human approval, see H0.1)

| Task | Decision and target | Accountable owner | Only permitted action a prediction may trigger |
| --- | --- | --- | --- |
| Booking outcome prediction | At booking, estimate patient-side noncompletion within 48h of booked start | TBD (clinical + operations lead) | Offer additional support (reminder call, transport help, interpreter confirmation). Never changes eligibility, priority or slot access. |
| Care access worklist | Which eligible referral needs review next | TBD | None from a model. Order = source priority, then waiting age. |
| Slot/routing optimization | Feasible clinician/time pairs | TBD | Propose; authoritative scheduler confirms. |
| Referral document extraction | Administrative fields with source spans | TBD | Populate a draft for human verification. |
| Capacity forecasting | Regional demand over a defined horizon | TBD | Inform staffing review. |
| Intervention effectiveness | Does additional support increase completed care | TBD (statistician) | Randomized operational pilot only after ethics determination. |
| Care gap closure | Open measure-defined gaps a home visit could close | TBD | Candidate list for human review. |

## Label definition (booking outcome)
Positive = patient no-show or patient-initiated cancellation inside the 48-hour window after booked start.
Provider cancellations, staffing gaps and documentation delays are a **separate operations label** and are never a patient attribute.
An unavailable label is unknown, not negative.
