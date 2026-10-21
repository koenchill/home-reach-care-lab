# Runbook: model monitoring (abstention and input drift)

Status: **draft, unapproved.** Owner: applied scientist (backup: ML engineer). Scoring is pilot-only and shadow by default
(ADR-0003); no operational workflow depends on it. These alerts exist only while `HOMEREACH_ENABLE_PILOT_PREDICTION=1`.

## Abstention rate (`ModelAbstentionHigh`)

`homereach_score_requests_total{outcome}` counts scoring requests as `scored` or `abstained`. An abstention is a request the service
declined: the model is unavailable or expired, or the inputs were outside what the model was validated on (it refuses rather than
extrapolate). The rate is `abstained / (abstained + scored)`, over a day. The counter is per process and resets on restart; the query
handles that.

1. Which kind? Expired model: the 90-day approval has lapsed; a person must re-register it. Input refusals: a caller is sending values
   outside the bounds (for example lead days or travel minutes). Look at the 4xx logs for the scoring route (`route`, `status`).
2. A high rate caused by a data change upstream is a drift signal too; check the next section.
3. If the model is expired or unsafe to serve, follow `model-rollback.md`.

## Input drift (`ModelInputDriftHigh`)

`homereach_model_input_psi_max` is the largest population stability index over the model's inputs and its score, comparing the last
7 days with the 30 days before. It is recomputed hourly and needs at least 200 scores in each window; below that the metric is **absent** and
`homereach_sli_measured{sli="model_input_drift_psi"}` is 0. Absent means "cannot assess", not "stable".

1. PSI of 0.10 or more is "watch" (review within a week); 0.25 or more is "action". `GET /api/v1/monitoring/model` shows the per-feature
   breakdown and thresholds. (The alert threshold, 0.2, is the SLI target in `observability/slo.py`.)
2. Find what changed: a source system field, a clinic opening, a seasonal effect, or a defect in the feature pipeline.
3. A named owner decides whether to pause display. This is never automatic. To pause: `model-rollback.md`.
