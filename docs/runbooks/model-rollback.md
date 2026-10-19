# Runbook: turn scoring off or back to shadow

Status: **draft, unapproved.** Owner: applied scientist, with the clinical lead. Scoring is a pilot-only, shadow-by-default
feature (ADR-0003). No operational workflow depends on it, so rolling back is always safe.

## When

Any of: drift at **action** level (PSI >= 0.25) on a window with enough data, calibration slope outside 0.8-1.2, failed
artifact verification or golden vectors, expired model (90 days from activation), a subgroup-performance concern, a safety
or equity complaint, an ethics/regulatory hold (H0.6, H6.1), or the owner's judgement.

## Steps

1. **Fastest:** set `score_display_mode=shadow`. Scores keep being recorded for evaluation but no one sees them. The support-score
   endpoint answers an identical 404 `score_unavailable` for shadow, holdout and stale cases.
2. **Full stop:** set `enable_pilot_prediction=false`. The prediction endpoint and display are disabled.
3. Confirm in `GET /api/v1/system/degraded-modes` that `current.scoring` shows `shadow` or `disabled`.
4. Staff message (from the catalog): "Support scores are unavailable. Continue with the standard process."
5. Record who, when, and why. The audit trail already records display and activation events.
6. Stop any running experiment through its stop endpoint with a stated reason; do not delete assignments or intervention logs.

## Coming back

Re-enter display only through the staged gates in `homereach.scoring.rollout` (shadow, limited display, full display; no skipping).
The gates report pass/fail only: a **person** with H5.1 (independent approval) and H6.x sign-off decides. The synthetic demo model
can never pass a gate and must not be used with real patients.

## Never

Substitute another model or a heuristic score; show a stale score; block, delay or reorder care because a score is missing;
edit a signed registry artifact in place.
