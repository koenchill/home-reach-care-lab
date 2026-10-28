"""Pilot-only scoring, monitoring and randomized-experiment endpoints.

* `POST /internal/v1/predictions` is machine-only: it requires a signed, expiring, single-command job claim. Human tokens cannot
  call it, and a human-token role cannot mint scores.
* `GET /api/v1/referrals/{id}/support-score` is the ONLY place a score is shown: referral detail, assigned coordinator or
  clinical reviewer, display mode on, never for holdout units, never when the score is stale. Lists never carry scores.
* Everything here is disabled unless the pilot flag is set, and the model is synthetic/demo-only until an independent approval
  record exists (human gate H5.1)."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Annotated, Any

import homereach_features as FL
from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import func, select

from homereach.domain.errors import DomainError, ProblemCode
from homereach.persistence import epoch
from homereach.persistence import models as M
from homereach.persistence import scores as SC
from homereach.persistence import services as svc
from homereach.persistence.db import tenant_session
from homereach.policy import matrix as PM
from homereach.scoring import experiment as EX
from homereach.scoring import monitoring as MON
from homereach.scoring.artifact import LoadedModel

from .auth import decode_claim
from .context import Ctx, open_ctx

PILOT = {"x-pilot-only": True, "x-synthetic-demo-model": True}
router = APIRouter(prefix="/api/v1")
internal_router = APIRouter(prefix="/internal/v1")
CtxDep = Annotated[Ctx, Depends(open_ctx)]

UNAVAILABLE = "no support score is available for this referral"
CAVEATS = [
    "Support-planning aid only. It is not a clinical risk assessment and is not a diagnosis.",
    "Never use it to deny, delay, reorder or end care, or to override clinical judgment.",
    "Trained on synthetic data; accuracy on real patients has not been established.",
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PredictionIn(Strict):
    appointment_id: str = Field(min_length=1, max_length=64)
    cutoff: AwareDatetime
    prior_missed: StrictInt
    contacts_before: StrictInt
    travel_minutes: StrictInt
    reminder_optin: StrictInt


class PowerIn(Strict):
    baseline_rate: float
    min_detectable_effect: float
    alpha: float = 0.05
    power: float = 0.8


class ArmIn(Strict):
    key: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9_]+$")
    label: str = Field(default="", max_length=80)
    interventions: list[str] = Field(default_factory=list, max_length=8)
    score_visible: bool = False


class ExperimentIn(Strict):
    title: str = Field(min_length=3, max_length=160)
    arms: list[ArmIn] = Field(min_length=2, max_length=6)
    holdout_fraction: float
    primary_metric: str = Field(min_length=3, max_length=160)
    baseline_rate: float
    min_detectable_effect: float
    alpha: float = 0.05
    power: float = 0.8


class StartIn(Strict):
    approval_ref: str = Field(min_length=4, max_length=128)


class StopIn(Strict):
    rationale: str = Field(min_length=1, max_length=500)


class UnitIn(Strict):
    referral_id: str = Field(min_length=1, max_length=64)


class InterventionIn(Strict):
    referral_id: str = Field(min_length=1, max_length=64)
    intervention: str = Field(min_length=1, max_length=48)
    delivered_at: AwareDatetime


# ---- machine identity ------------------------------------------------------------------------------
def open_job_ctx(request: Request) -> Iterator[Ctx]:
    """Machine-only dependency: the principal comes from a verified, unexpired, single-command signed claim."""
    st = request.app.state
    now = st.clock()
    header = request.headers.get("x-job-claim")
    if not header:
        raise DomainError(ProblemCode.AUTHENTICATION_REQUIRED, "a signed job claim is required")
    claim = decode_claim(header)
    with st.session_factory() as s:  # the epoch is deployment-wide, so no tenant context is needed to read it
        min_epoch = epoch.effective_epoch(s, st.settings.recovery_epoch)
    principal = PM.principal_from_claim(claim, st.keys["job"], now, min_epoch)
    corr = request.state.request_id
    with tenant_session(st.session_factory, principal.tenant_id) as s:
        yield Ctx(request, s, principal, now, corr)


JobDep = Annotated[Ctx, Depends(open_job_ctx)]


def _model(ctx: Ctx) -> LoadedModel:
    """The loaded, verified model, or `score_unavailable`. The service never substitutes another model."""
    st = ctx.app_state
    model: LoadedModel | None = getattr(st, "model", None)
    if not st.settings.enable_pilot_prediction or model is None:
        raise DomainError(ProblemCode.SCORE_UNAVAILABLE, "pilot prediction is not enabled")
    model.ensure_current(ctx.now)
    return model


# ---- prediction ------------------------------------------------------------------------------------
@internal_router.post("/predictions", status_code=201, openapi_extra=PILOT, tags=["pilot"])
def create_prediction(body: PredictionIn, ctx: JobDep) -> dict:
    """Compute and store one immutable score for one booking. Machine-only; pilot-only."""
    score_requests = ctx.app_state.metrics.score_requests
    try:
        model = _model(ctx)
    except DomainError as e:
        if e.code is ProblemCode.SCORE_UNAVAILABLE:
            score_requests.inc(outcome="abstained")  # the service declines rather than substitute another model
        raise
    appt = svc.get_appointment(ctx.session, ctx.tenant, body.appointment_id)
    ref = svc.get_referral(ctx.session, ctx.tenant, appt.referral_id)
    ctx.authorize("prediction.internal", svc.referral_resource(ref), PM.TREATMENT, kind="decision",
                  details={"appointment_id": appt.id, "model_version": model.model_version})
    ctx.rate_limit("predictions", ctx.app_state.settings.prediction_rate_per_minute)
    if appt.state not in SC.SCORABLE_APPT_STATES:
        raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "only an active, booked appointment can be scored")
    if body.cutoff > ctx.now or body.cutoff > appt.start:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "feature cutoff must not be after now or after the planned start")
    # Calendar days of lead time in the visit's own time zone, exactly as the training data counts them (shared feature library,
    # INT-4). Derived server-side, never client-supplied. Travel minutes are the minutes stored when the visit was booked.
    # The request still carries them, and a value that disagrees with the booking is refused.
    if appt.travel_minutes is None:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "travel minutes were not recorded when this visit was booked")
    if body.travel_minutes is not None and body.travel_minutes != appt.travel_minutes:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "travel minutes are recorded at booking and this request disagrees")
    try:
        lead = FL.lead_days(FL.local_date(appt.start, appt.tz), FL.local_date(body.cutoff, appt.tz))
    except FL.FeatureError as e:
        raise DomainError(ProblemCode.VALIDATION_ERROR, str(e)) from None
    try:
        features = model.validate_vector({
            "lead_days": lead, "prior_missed": body.prior_missed, "contacts_before": body.contacts_before,
            "travel_minutes": appt.travel_minutes, "reminder_optin": body.reminder_optin})
    except DomainError:
        score_requests.inc(outcome="abstained")  # inputs outside what the model was validated on: it refuses instead of extrapolating
        raise
    p = model.score(features)
    s = SC.create_score(ctx.session, ref=ref, appt=appt, cutoff=body.cutoff, features=features, probability=p,
                        above=p >= model.threshold, model=model, requested_by=ctx.actor, now=ctx.now,
                        ttl=_ttl(ctx), intended_use=model.artifact["intended_use"])
    score_requests.inc(outcome="scored")
    return {"score_id": s.id, "appointment_id": appt.id, "model_version": s.model_version, "feature_version": s.feature_version,
            "probability": s.probability, "above_operating_point": s.above_operating_point,
            "computed_at": s.computed_at.isoformat(), "expires_at": s.expires_at.isoformat(), "demo_only": model.demo_only,
            "displayed": False, "note": "stored only; display is governed separately and may be off"}


def _ttl(ctx: Ctx) -> timedelta:
    return timedelta(hours=ctx.app_state.settings.score_ttl_hours)


def _is_holdout(ctx: Ctx, referral_id: str) -> bool:
    return ctx.session.execute(
        select(M.ExperimentAssignment.id).join(M.ExperimentDef, M.ExperimentDef.id == M.ExperimentAssignment.experiment_id)
        .where(M.ExperimentAssignment.tenant_id == ctx.tenant, M.ExperimentAssignment.unit_id == referral_id,
               M.ExperimentAssignment.arm == EX.HOLDOUT, M.ExperimentDef.status == "running")).first() is not None


@router.get("/referrals/{referral_id}/support-score", openapi_extra=PILOT, tags=["pilot"])
def get_support_score(referral_id: str, ctx: CtxDep) -> dict:
    """The only score display surface. Pilot-only; synthetic demo model."""
    ref = svc.get_referral(ctx.session, ctx.tenant, referral_id)
    ctx.authorize("score.view", svc.referral_resource(ref), PM.TREATMENT, kind="read")
    model = _model(ctx)
    unavailable = DomainError(ProblemCode.SCORE_UNAVAILABLE, UNAVAILABLE)
    if ctx.app_state.settings.score_display_mode != "display" or _is_holdout(ctx, ref.id):
        raise unavailable  # shadow mode / holdout: identical response so neither state is revealed
    s = SC.latest_for_referral(ctx.session, ctx.tenant, ref.id)
    if s is None:
        raise unavailable
    reason = SC.invalidation_reason(ctx.session, s, ctx.now, model)
    if reason:
        raise DomainError(ProblemCode.SCORE_EXPIRED, "the score no longer applies to this booking", {"reason": reason})
    ctx.session.add(M.ScoreDisplayLog(id=svc.new_id("sdl"), tenant_id=ctx.tenant, score_id=s.id, referral_id=ref.id,
                                      viewer=ctx.actor, model_version=s.model_version, shown_at=ctx.now))
    ctx.app_state.audit_sink.append(ctx.session, kind="score_display", actor=ctx.actor, tenant=ctx.tenant,
                                    action="score.view", purpose=PM.TREATMENT, result="allow",
                                    correlation_id=ctx.correlation_id, object=f"score:{s.id}",
                                    details={"model_version": s.model_version, "referral_id": ref.id})
    return {"score_id": s.id, "referral_id": ref.id, "appointment_id": s.appointment_id,
            "probability": round(s.probability, 2), "above_operating_point": s.above_operating_point,
            "model_version": s.model_version, "feature_version": s.feature_version, "inputs": s.features,
            "computed_at": s.computed_at.isoformat(), "expires_at": s.expires_at.isoformat(),
            "planned_start": s.planned_start.isoformat(), "demo_only": model.demo_only,
            "intended_use": s.intended_use, "prohibited_uses": model.artifact["prohibited_uses"], "caveats": CAVEATS}


# ---- degraded modes ----------------------------------------------------------------------------------
@router.get("/system/degraded-modes")
def degraded_modes(ctx: CtxDep) -> dict:
    """What keeps working, what stops and what must never happen for each dependency, plus the scoring state this node sees."""
    from homereach.domain.degraded import catalog
    ctx.authorize("workspace.read", None, PM.OPERATIONS)
    st = ctx.app_state
    model: LoadedModel | None = getattr(st, "model", None)
    if not st.settings.enable_pilot_prediction:
        scoring = "disabled"
    elif model is None or ctx.now >= model.expires_at:
        scoring = "unavailable"
    else:
        scoring = "display" if st.settings.score_display_mode == "display" else "shadow"
    return {"current": {"scoring": scoring}, "modes": catalog()}


# ---- monitoring ------------------------------------------------------------------------------------
@router.get("/monitoring/model", openapi_extra=PILOT, tags=["pilot"])
def model_monitoring(ctx: CtxDep, baseline_days: int = Query(30, ge=1, le=180), recent_days: int = Query(7, ge=1, le=60)) -> dict:
    ctx.authorize("monitoring.read", None, PM.MODEL_GOV)
    model = _model(ctx)
    split = ctx.now - timedelta(days=recent_days)
    start = split - timedelta(days=baseline_days)

    def window(lo: datetime, hi: datetime) -> list[dict]:
        rows = ctx.session.execute(select(M.ScoreInstance.features, M.ScoreInstance.probability).where(
            M.ScoreInstance.tenant_id == ctx.tenant, M.ScoreInstance.computed_at >= lo, M.ScoreInstance.computed_at < hi)).all()
        return [{"features": f, "probability": p} for f, p in rows]

    report = MON.drift_report(window(start, split), window(split, ctx.now + timedelta(seconds=1)), model.features)
    return {"model_version": model.model_version, "approval_status": model.approval_status, "demo_only": model.demo_only,
            "model_expires_at": model.expires_at.isoformat(), "display_mode": ctx.app_state.settings.score_display_mode,
            "windows": {"baseline_days": baseline_days, "recent_days": recent_days}, "drift": report,
            "thresholds": {"psi_watch": MON.PSI_WATCH, "psi_action": MON.PSI_ACTION, "min_window": MON.MIN_WINDOW}}


# ---- experiments -----------------------------------------------------------------------------------
def _experiment(ctx: Ctx, exp_id: str) -> M.ExperimentDef:
    e = ctx.session.get(M.ExperimentDef, exp_id)
    if e is None or e.tenant_id != ctx.tenant:
        raise DomainError(ProblemCode.NOT_FOUND, "experiment not found")
    return e


def _exp_view(e: M.ExperimentDef) -> dict[str, Any]:
    return {"id": e.id, "title": e.title, "status": e.status, "arms": e.arms, "holdout_fraction": e.holdout_fraction,
            "primary_metric": e.primary_metric, "baseline_rate": e.baseline_rate,
            "min_detectable_effect": e.min_detectable_effect, "alpha": e.alpha, "power": e.power,
            "required_per_arm": e.required_per_arm, "approval_ref": e.approval_ref,
            "ethics_determined": EX.ethics_determination()["decided"],
            "started_at": e.started_at.isoformat() if e.started_at else None,
            "stopped_at": e.stopped_at.isoformat() if e.stopped_at else None}


@router.post("/experiments/power-calculation")
def power_calculation(body: PowerIn, ctx: CtxDep) -> dict:
    ctx.authorize("experiment.manage", None, PM.RESEARCH, kind="read")
    n = EX.required_per_arm(body.baseline_rate, body.min_detectable_effect, body.alpha, body.power)
    return {"required_per_arm": n, "assumptions": {**body.model_dump(), "test": "two-sided two-proportion z, normal approximation",
                                                   "equal_allocation": True}}


@router.post("/experiments", status_code=201)
def create_experiment(body: ExperimentIn, ctx: CtxDep) -> dict:
    ctx.authorize("experiment.manage", None, PM.RESEARCH, kind="decision")
    arms = EX.validate_arms([a.model_dump() for a in body.arms], body.holdout_fraction)
    n = EX.required_per_arm(body.baseline_rate, body.min_detectable_effect, body.alpha, body.power)
    e = M.ExperimentDef(
        id=svc.new_id("exp"), tenant_id=ctx.tenant, title=body.title, status="draft", arms=arms,
        holdout_fraction=body.holdout_fraction, salt=secrets.token_hex(16), primary_metric=body.primary_metric,
        baseline_rate=body.baseline_rate, min_detectable_effect=body.min_detectable_effect, alpha=body.alpha, power=body.power,
        required_per_arm=n, created_by=ctx.actor, created_at=ctx.now)
    ctx.session.add(e)
    return _exp_view(e)


@router.get("/experiments/{experiment_id}")
def get_experiment(experiment_id: str, ctx: CtxDep) -> dict:
    ctx.authorize("experiment.manage", None, PM.RESEARCH)
    return _exp_view(_experiment(ctx, experiment_id))


@router.post("/experiments/{experiment_id}/start")
def start_experiment(experiment_id: str, body: StartIn, ctx: CtxDep) -> dict:
    ctx.authorize("experiment.manage", None, PM.RESEARCH, kind="decision")
    e = _experiment(ctx, experiment_id)
    if e.status != "draft":
        raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "only a draft experiment can be started")
    if ctx.app_state.settings.env == "production":
        raise DomainError(ProblemCode.VALIDATION_ERROR, EX.production_start_problem())
    # The reference is stored. It is not an ethics determination (ethics_determined stays false).
    e.status, e.approval_ref, e.started_at = "running", body.approval_ref, ctx.now
    return _exp_view(e)


@router.post("/experiments/{experiment_id}/stop")
def stop_experiment(experiment_id: str, body: StopIn, ctx: CtxDep) -> dict:
    ctx.authorize("experiment.manage", None, PM.RESEARCH, kind="decision", details={"rationale_len": len(body.rationale)})
    e = _experiment(ctx, experiment_id)
    if e.status != "running":
        raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "only a running experiment can be stopped")
    e.status, e.stopped_at = "stopped", ctx.now
    return _exp_view(e)


def _running(ctx: Ctx, experiment_id: str) -> M.ExperimentDef:
    e = _experiment(ctx, experiment_id)
    if e.status != "running":
        raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "the experiment is not running")
    return e


@router.post("/experiments/{experiment_id}/assignments", status_code=201)
def assign_unit(experiment_id: str, body: UnitIn, ctx: CtxDep) -> dict:
    """Deterministic, idempotent: asking twice returns the same recorded arm; nobody can choose or change it."""
    ref = svc.get_referral(ctx.session, ctx.tenant, body.referral_id)
    ctx.authorize("intervention.log", svc.referral_resource(ref), PM.OPERATIONS, kind="decision")
    e = _running(ctx, experiment_id)
    row = ctx.session.execute(select(M.ExperimentAssignment).where(
        M.ExperimentAssignment.experiment_id == e.id, M.ExperimentAssignment.unit_id == ref.id)).scalars().first()
    created = row is None
    if row is None:
        arm, b = EX.assign_arm(e.salt, ref.id, e.arms, e.holdout_fraction)
        row = M.ExperimentAssignment(id=svc.new_id("asg"), tenant_id=ctx.tenant, experiment_id=e.id, unit_id=ref.id, arm=arm,
                                     bucket=b, assigned_at=ctx.now)
        ctx.session.add(row)
    arm_def = next(a for a in e.arms if a["key"] == row.arm)
    return {"experiment_id": e.id, "referral_id": ref.id, "arm": row.arm, "created": created,
            "allowed_interventions": arm_def["interventions"], "usual_care_only": row.arm == EX.HOLDOUT}


@router.post("/experiments/{experiment_id}/interventions", status_code=201)
def log_intervention(experiment_id: str, body: InterventionIn, ctx: CtxDep) -> dict:
    ref = svc.get_referral(ctx.session, ctx.tenant, body.referral_id)
    ctx.authorize("intervention.log", svc.referral_resource(ref), PM.OPERATIONS, kind="decision")
    e = _running(ctx, experiment_id)
    row = ctx.session.execute(select(M.ExperimentAssignment).where(
        M.ExperimentAssignment.experiment_id == e.id, M.ExperimentAssignment.unit_id == ref.id)).scalars().first()
    if row is None:
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "assign the referral to an arm before logging an intervention")
    if row.arm == EX.HOLDOUT:
        raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "this referral is in the usual-care arm: no study intervention may be logged")
    arm_def = next(a for a in e.arms if a["key"] == row.arm)
    if body.intervention not in arm_def["interventions"]:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "intervention is not part of this arm",
                          {"allowed": arm_def["interventions"]})
    if body.delivered_at > ctx.now:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "delivered_at cannot be in the future")
    informed = ctx.session.execute(select(func.count()).select_from(M.ScoreDisplayLog).where(
        M.ScoreDisplayLog.tenant_id == ctx.tenant, M.ScoreDisplayLog.referral_id == ref.id,
        M.ScoreDisplayLog.viewer == ctx.actor)).scalar_one() > 0  # derived, never self-reported
    log = M.InterventionLog(id=svc.new_id("ivn"), tenant_id=ctx.tenant, experiment_id=e.id, unit_id=ref.id, arm=row.arm,
                            intervention=body.intervention, delivered_by=ctx.actor, delivered_at=body.delivered_at,
                            score_informed=informed)
    ctx.session.add(log)
    return {"id": log.id, "arm": row.arm, "intervention": log.intervention, "score_informed": informed}


@router.get("/experiments/{experiment_id}/report")
def experiment_report(experiment_id: str, ctx: CtxDep) -> dict:
    ctx.authorize("experiment.manage", None, PM.RESEARCH)
    e = _experiment(ctx, experiment_id)
    assigned = dict(ctx.session.execute(select(M.ExperimentAssignment.arm, func.count()).where(
        M.ExperimentAssignment.experiment_id == e.id).group_by(M.ExperimentAssignment.arm)).all())
    delivered: dict[str, dict[str, int]] = {}
    for arm, iv, n in ctx.session.execute(select(M.InterventionLog.arm, M.InterventionLog.intervention, func.count()).where(
            M.InterventionLog.experiment_id == e.id).group_by(M.InterventionLog.arm, M.InterventionLog.intervention)).all():
        delivered.setdefault(arm, {})[iv] = n
    smallest = min((assigned.get(a["key"], 0) for a in e.arms), default=0)
    return {"experiment": _exp_view(e), "assigned_by_arm": assigned, "interventions_by_arm": delivered,
            "sample_ratio_check": EX.sample_ratio_check(assigned, e.arms, e.holdout_fraction),
            "progress": {"smallest_arm": smallest, "required_per_arm": e.required_per_arm,
                         "complete": smallest >= e.required_per_arm},
            "note": "Outcomes are analysed offline under the pre-registered plan after the label horizon matures; this report "
                    "contains assignment and delivery counts only."}
