# Model card: booking-outcome prediction (SYNTHETIC)

Model version: `booking-logreg-757ccf81`  |  Dataset digest: `757ccf81a0a36338bfe96f3c0d62f52fc4890bd2181944bd08e612880c8db494`  |  Artifact digest: `e501ef461cc17c12215d82d3130e98bd5fbe87e44f09e7cf0482ff7120e9e33b`

> Fictional data from a disclosed generator. Nothing here is evidence about real patients or real-world performance.

## Intended use
Offer additional support (reminder call, transport help, interpreter confirmation) to a booked patient. It never changes eligibility, priority, queue order or slot access.

## Prohibited uses
- Denying, delaying or de-prioritizing care or scheduling access.
- Clearing or creating clinical holds, or any eligibility decision.
- Scoring patients who are not booked (the model was trained only on booked appointments).
- Estimating the causal benefit of a support action (a risk score is not a treatment-response estimate).
- Use on real patient data before independent approval (human gate H5.1).

## Training population and dates
- calibration: 600 rows (592 with known labels), 2026-06-01 to 2026-06-30
- test: 700 rows (686 with known labels), 2026-08-01 to 2026-08-31
- train: 2500 rows (2452 with known labels), 2026-01-01 to 2026-05-31
- validation: 600 rows (595 with known labels), 2026-07-01 to 2026-07-31
- Patients are artificial and each appears once; patient overlap between cohorts is 0.
- 271 of 700 test patients have prior history (counted strictly before prediction time).
- Only booked appointments are represented. Only booked appointments are represented; probabilities are NOT valid for unscheduled referred patients.

## Label
- Positive: patient no-show or patient-initiated cancellation within 48h after the booked start.
- labels in a feed gap are UNKNOWN and excluded, never negative.
- provider/operational noncompletion; an operations metric, never a patient attribute.

## Features and excluded proxies
- Model inputs (booking-features-v1): lead_days, prior_missed, contacts_before, travel_minutes, reminder_optin.
- Audit-only (never inputs): language, region.
- Suspected proxy `contacts_before`: dropping costs little on validation; viable to drop (validation AP cost -0.000). Decision: pending human review (H0.5 subgroup attribute approval and clinical/privacy lead); recorded in the model card.
- Suspected proxy `travel_minutes`: dropping costs little on validation; viable to drop (validation AP cost 0.001). Decision: pending human review (H0.5 subgroup attribute approval and clinical/privacy lead); recorded in the model card.

## Operating point
- Threshold 0.200 (capacity cutoff 0.175, cost-ratio cutoff 0.200), chosen on validation.
- Validation: flags 0.143 of visits, precision 0.271, recall 0.299.
- Test at the same threshold: flags 0.144, precision 0.293, recall 0.290.
- The cutoff is the stricter of (a) the score of the last patient the declared support capacity can serve and (b) the probability at which one unneeded call costs as much as 1/4 of a missed visit. Capacity and costs here are ILLUSTRATIVE; real values must come from operations (human gate H5.1).

## Results on the untouched test cohort
- n=686, positives=100, prevalence=0.1458.
- Average precision 0.2353 (95% interval 0.1730 to 0.3226); 1.61x the prevalence baseline.
- ROC AUC 0.5977 (secondary). Brier 0.1217; Brier skill vs the training-prevalence forecast 0.024.
- Calibration slope 0.746, intercept (slope fixed at 1) 0.050.
- Top 20%: precision 0.241, recall 0.330.
- Ranking is roughly 1.6x better than chance by average precision; probabilities are only modestly better than always predicting the base rate (Brier skill vs the training-prevalence forecast 0.024). Synthetic subgroup numbers do not establish fairness.

## Selection
- highest validation average precision; prefer calibrated logistic when within 0.01 AP of the best (ADR-0002). Chosen: `calibrated_logistic`. The superseded Brier rule would have chosen `calibrated_logistic`.
- The generator draws outcomes from a logistic-shaped function, so a logistic model is expected to do well; see the disclosure in the report.

## Subgroup results (audit only)
- language=en: n=535, prevalence 0.138, mean predicted 0.137, flagged 0.125, AP 0.244
- language=es: n=86, prevalence 0.105, mean predicted 0.149, flagged 0.174, AP suppressed (< 10 positives)
- language=other: n=65, prevalence 0.262, mean predicted 0.156, flagged 0.262, AP 0.250
- region=east: n=181, prevalence 0.166, mean predicted 0.136, flagged 0.088, AP 0.277
- region=north: n=192, prevalence 0.104, mean predicted 0.129, flagged 0.104, AP 0.219
- region=south: n=172, prevalence 0.151, mean predicted 0.141, flagged 0.169, AP 0.233
- region=west: n=141, prevalence 0.170, mean predicted 0.159, flagged 0.241, AP 0.280
- Intersections are reported only at or above the predeclared minimum count. Synthetic subgroup numbers do not establish fairness.

## Known failure modes
- Probabilities are only modestly better than the base rate; ranking is the useful signal.
- Not valid for unscheduled patients, new services, new regions or real data.
- Contact attempts and travel minutes may encode neighbourhood, income or race; drift or policy changes can shift them.
- Feedback loop: once support is triggered, future labels reflect it. Keep the randomized holdout.

## Monitoring plan
- Daily: input drift (population stability per feature), score distribution, abstention rate, data freshness.
- Monthly: calibration and recall on mature labels. Thresholds that trigger review, retraining or rollback are predeclared in the monitoring configuration.
- Owner responds: applied science lead (named by operations before any pilot).

## Ownership, approval and retirement
- Owner: applied science lead (role; person to be named). Decision owner for use: operations leader.
- Approval status: **synthetic_demo_only**. Approved by: none. Approval date: none. Required: independent reviewer approval record (H5.1), clinical review, privacy review, KMS-held signing key.
- Expires 90 days after signing unless re-approved. Retire on: model replacement, feature or source change, failed monitoring thresholds, or loss of the intended use.
