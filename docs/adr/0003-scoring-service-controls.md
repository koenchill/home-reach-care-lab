# ADR-0003: Scoring service controls

Status: accepted for the synthetic pilot. Nothing here approves a model for real patients (human gate H5.1).

## Decision

1. **Serve only a verified signed artifact.** The backend loads `booking_model.json` (pure arithmetic, no training code). It checks
   schema, content digest, HMAC signature and golden vectors before the first score. Any failure stops startup; there is no
   fallback model. In `production` the artifact must have an `approved` record and a non-development signing key.
2. **Pilot flag, off by default.** `HOMEREACH_ENABLE_PILOT_PREDICTION=1` enables prediction. Routes carry `x-pilot-only` in OpenAPI.
3. **Machine-only prediction.** `POST /internal/v1/predictions` accepts only a signed, expiring, single-command job claim
   (`X-Job-Claim`). Human tokens are refused. Lead time is derived server-side from the booking; extra or out-of-range features
   are rejected, so post-outcome columns cannot reach the model.
4. **Immutable, bound scores.** A score binds referral source version, appointment, planned start, cutoff, feature version and
   model version. Only the lifecycle fields change, and only to invalidate. Cancellation, an exception, a source change, a
   reschedule, a model/feature-version change or expiry invalidate it; hooks invalidate eagerly and every read re-checks.
5. **One display surface.** `GET /api/v1/referrals/{id}/support-score` for assigned coordinators and clinical reviewers, only in
   `display` mode (default `shadow`), never for holdout units, never when stale. Every display is logged (`ScoreDisplayLog` and the
   audit chain). Lists, queue order and appointment views never carry scores. Shadow mode and holdout look identical to callers.
6. **Randomized holdout.** Holdout units receive usual care only: no study intervention, no score. Assignment is a salted hash,
   recorded once, never chosen by a caller. Starting an experiment records a governance approval reference. A sample-ratio check
   flags broken randomization. `score_informed` on an intervention is derived from the display log, never self-reported.
7. **Monitoring recommends, humans decide.** PSI per feature and for the score between two windows (watch 0.10, action 0.25).
   Too little data reports `insufficient_data`, never "ok". Pausing display is a named human decision.

## Consequences

The prediction path needs a feature-building job that does not exist yet (it would read warehouse features at the cutoff); until
then callers supply the inputs. Operating point, cost ratio and capacity remain illustrative until real data and an approver exist.
