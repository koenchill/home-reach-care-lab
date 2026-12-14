# ADR-0006: One shared feature library

Status: accepted for the synthetic prototype.

## Problem

The model is trained in `science` and served by `backend`. Both need the same feature names, order and bounds, the same way of
counting lead time, and the same input checks. Before this change each side had its own copy, and they had already drifted in
one place that matters:

- **Lead time.** Training data records the booking date and the visit date and counts calendar days between them. Serving
  counted elapsed 24-hour periods between two timestamps. A cutoff at 23:30 the evening before a 09:00 visit is 1 day in
  training and 0 days in serving, so a real booking could be scored on a different input than the model had learned from.
- **Input checks.** Two implementations with different error types and messages.
- **Bounds.** Held in the signed artifact and in science code, with nothing comparing them to what the service enforces.

## Decision

1. **`app/features` (`homereach_features`) is the only definition.** Names, order, bounds, audit-only and forbidden columns,
   `lead_days`, `validate_vector`, and the contract fingerprint. Standard library only. `science` re-exports it (it adds only the
   numpy matrix helper), and `backend` imports it directly.
2. **Lead time is whole calendar days in the visit's own time zone** (`local_date`, then `lead_days`). Never UTC dates, never
   elapsed hours, and naive times are refused. This matches how the training data is built. Serving now uses it.
3. **A model must match the library to load.** `check_artifact_contract` compares the artifact's feature version, feature list
   (including order) and bounds with the library's. A mismatch refuses to load, after the signature check and before the
   golden-vector check. A retrained model needs a matching service, and the reverse.
4. **Tested from both sides.** `backend/tests/test_feature_parity.py` re-derives every one of the 2,500 synthetic training rows the
   way serving does, from timestamps at 23:30, and requires an identical vector. `app/science/tests` require that science uses the
   library's own objects and that its rows agree with the library's `lead_days`. The library has its own tests, run in the
   `science` CI job.
5. **Packaging.** It is installed with `--no-deps` next to each consumer. The container build gets it as a named build context
   (`docker build --build-context features=app/features backend`), so the image's build context stays `backend/`.

## What this does not do

- **No hosted warehouse and no partner source.** The in-repository change feed and `analytical_fact` table are built (see the
  update below). A warehouse product and a real source still need H2.1 and H3.1. Nothing here connects to one.
- **Reminder opt-in is still a caller-supplied integer.** No consent row stores it. Travel minutes are recorded on the
  appointment at booking and copied onto the published fact. Prior misses and contacts are counted from analytical facts
  (the update below).

- **Score math is not shared.** Scoring (`_score`) is still implemented on both sides; the signed golden vectors in the artifact
  check it at every load. Moving it into the library would remove the last copy.
- **Not a drift detector.** Bounds guard inputs; monitoring for distribution drift is separate (`scoring/monitoring.py`).

## Update

The change feed (`change_feed`) and the analytical store (`analytical_fact`) now exist in this repository, with a lag metric.
`prior_missed_before`, `contacts_before_cutoff` and `travel_minutes_before` in this library read those facts at a cutoff.
`FEATURE_VERSION` is unchanged:
the five feature names and bounds are the same. Science builds a vector from the export (`homereach_science.warehouse`) and does
not import the scheduling database. The frozen training CSV is still produced by the synthetic generator.

## Consequences

- Changing a feature is a deliberate, visible act: edit the library, bump `FEATURE_VERSION`, retrain, redeploy, and the old model is refused.
- `lead_days` for existing stored scores was computed the old way; those rows are immutable history (each score keeps its feature
  version and inputs). Nothing is recomputed.