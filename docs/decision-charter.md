# Decision charter

On 2026-10-28 Ezra Enchill, percythedragonslayer@gmail.com, was recorded as the owner of each task (H0.1, GOV-1). That record does not approve an intended use for real patients, adopt a licensed care-gap measure, or sign monitoring thresholds.

| Task | Decision and target | Accountable owner | Only permitted action a prediction may trigger |
| --- | --- | --- | --- |
| Booking outcome prediction | At booking, estimate patient-side noncompletion within 48h of booked start | Ezra Enchill, percythedragonslayer@gmail.com | Offer additional support (reminder call, transport help, interpreter confirmation). Never changes eligibility, priority or slot access. |
| Care access worklist | Which eligible referral needs review next | Ezra Enchill, percythedragonslayer@gmail.com | None from a model. Order = source priority, then waiting age. |
| Slot/routing optimization | Feasible clinician/time pairs | Ezra Enchill, percythedragonslayer@gmail.com | Propose; authoritative scheduler confirms. |
| Referral document extraction | Administrative fields with source spans | Ezra Enchill, percythedragonslayer@gmail.com | Populate a draft for human verification. |
| Capacity forecasting | Regional demand over a defined horizon | Ezra Enchill, percythedragonslayer@gmail.com | Inform staffing review. |
| Intervention effectiveness | Does additional support increase completed care | Ezra Enchill, percythedragonslayer@gmail.com | Randomized operational pilot only after ethics determination. |
| Care gap closure | Open measure-defined gaps a home visit could close | Ezra Enchill, percythedragonslayer@gmail.com | Candidate list for human review. |

## Label definition (booking outcome)
Positive = patient no-show or patient-initiated cancellation inside the 48-hour window after booked start.
Provider cancellations, staffing gaps and documentation delays are a **separate operations label** and are never a patient attribute.
An unavailable label is unknown, not negative.
