"""Staged-rollout gates for score display. A gate only REPORTS pass/fail with reasons: nothing here advances a stage. Moving
stages is a named human decision (the sign-off reference is itself a gate input) and rollback is configuration:
set `HOMEREACH_SCORE_DISPLAY_MODE=shadow` (display off, scoring continues), `HOMEREACH_ENABLE_PILOT_PREDICTION=0` (off), or point
`HOMEREACH_REGISTRY_DIR` at the previous signed artifact and restart (verified at startup)."""

from __future__ import annotations

from dataclasses import dataclass

STAGES = ("shadow", "limited_display", "full_display")
MIN_SHADOW = {"limited_display": 1000, "full_display": 5000}
MIN_LABELS = {"limited_display": 500, "full_display": 2000}
SLOPE_RANGE = (0.8, 1.2)


@dataclass(frozen=True)
class GateInputs:
    current_stage: str
    approval_status: str
    approval_record_ref: str | None
    shadow_scores: int
    prospective_labels: int
    calibration_slope: float | None
    drift_overall: str  # stable | watch | action | unknown
    open_safety_incidents: int
    responders_named: bool
    holdout_configured: bool
    human_signoff_ref: str | None


@dataclass(frozen=True)
class GateResult:
    target: str
    passed: bool
    reasons: tuple[str, ...]


def evaluate_gate(target: str, g: GateInputs) -> GateResult:
    if target not in STAGES or g.current_stage not in STAGES:
        return GateResult(target, False, ("unknown stage",))
    if target == "shadow":
        return GateResult(target, True, ())  # rolling back to shadow is always allowed
    r: list[str] = []
    if STAGES.index(target) != STAGES.index(g.current_stage) + 1:
        r.append(f"stages cannot be skipped (currently {g.current_stage})")
    if g.approval_status != "approved" or not g.approval_record_ref:
        r.append("no independent approval record (a synthetic_demo_only model can never pass)")
    if g.shadow_scores < MIN_SHADOW[target]:
        r.append(f"needs at least {MIN_SHADOW[target]} shadow scores (has {g.shadow_scores})")
    if g.prospective_labels < MIN_LABELS[target]:
        r.append(f"needs at least {MIN_LABELS[target]} matured prospective labels (has {g.prospective_labels})")
    if g.calibration_slope is None or not SLOPE_RANGE[0] <= g.calibration_slope <= SLOPE_RANGE[1]:
        r.append(f"calibration slope must be within {SLOPE_RANGE} on prospective data")
    if g.drift_overall not in ("stable", "watch"):
        r.append(f"drift status '{g.drift_overall}' blocks advancement")
    if g.open_safety_incidents:
        r.append("open safety incidents must be closed first")
    if not g.responders_named:
        r.append("named responders for drift and safety alerts are required")
    if not g.holdout_configured:
        r.append("a randomized holdout must be configured to measure benefit")
    if not g.human_signoff_ref:
        r.append("a named human sign-off reference is required")
    return GateResult(target, not r, tuple(r))
