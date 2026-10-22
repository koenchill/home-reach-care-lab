"""Lone-worker alerts API: list, acknowledge, close (`persistence/safety.py`, `docs/runbooks/lone-worker.md`).

Nothing here contacts anyone. It records who is responsible and what the outcome was; the people and the phone calls are the runbook.
Free text (the outcome note) is stored on the record and shown to responders; it is never written to the audit chain.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, ConfigDict, Field

from homereach.persistence import safety
from homereach.policy import matrix as PM

from .context import Ctx, open_ctx

router = APIRouter(prefix="/api/v1/safety", tags=["lone-worker safety"])
CtxDep = Annotated[Ctx, Depends(open_ctx)]
AlertPath = Annotated[str, Path(pattern=r"^sa-[0-9a-f]{12}$")]


class SafetyCloseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["safe", "unreachable_escalated", "emergency_called"]
    comment: str = Field(default="", max_length=300, description="What was done and who was reached. No patient identifiers.")


@router.get("/alerts")
def list_alerts(ctx: CtxDep) -> dict:
    """Open alerts (oldest first) then those closed in the last 7 days. Any checked-in visit that is past its planned end plus grace
    and has no alert yet is recorded as one first, so the list is complete the moment someone looks."""
    ctx.authorize("safety.read", None, PM.OPERATIONS)
    raised = safety.raise_due(ctx.session, ctx.app_state.audit_sink, ctx.tenant, ctx.now, ctx.correlation_id)
    if raised:
        ctx.app_state.metrics.safety_alerts_raised.inc(len(raised))
    rows = safety.listing(ctx.session, ctx.tenant, ctx.now)
    return {
        "as_of": ctx.now.isoformat(),
        "clocks_minutes": {"grace": int(safety.POLICY.grace.total_seconds() // 60),
                           "primary_ack": int(safety.POLICY.primary_ack.total_seconds() // 60),
                           "backup_ack": int(safety.POLICY.backup_ack.total_seconds() // 60)},
        "alerts": [safety.view(r, ctx.now) for r in rows],
        "limits": [
            "Nothing here calls, messages or pages anyone. Follow the lone-worker runbook and use the phone numbers in the downtime export.",
            "An alert closes only when a person records an outcome. A late check-out does not close it.",
            "The clocks are proposals until the clinical lead and operations leader confirm them.",
        ],
    }


@router.post("/alerts/{alert_id}/acknowledge")
def acknowledge_alert(alert_id: AlertPath, ctx: CtxDep) -> dict:
    """Say that you have taken this alert and are acting on it. The first acknowledgement stands."""
    ctx.authorize("safety.acknowledge", None, PM.OPERATIONS, details={"alert_id": alert_id})
    ctx.rate_limit("safety", ctx.app_state.settings.command_rate_per_minute)
    row = safety.get_alert(ctx.session, ctx.tenant, alert_id)
    safety.acknowledge(ctx.session, ctx.app_state.audit_sink, ctx.principal, row, ctx.now, ctx.correlation_id)
    return safety.view(row, ctx.now)


@router.post("/alerts/{alert_id}/close")
def close_alert(alert_id: AlertPath, body: SafetyCloseIn, ctx: CtxDep) -> dict:
    """Record the outcome (safe, unreachable and escalated, or emergency services called). It cannot be changed afterwards."""
    ctx.authorize("safety.close", None, PM.OPERATIONS, details={"alert_id": alert_id, "outcome": body.outcome})
    ctx.rate_limit("safety", ctx.app_state.settings.command_rate_per_minute)
    row = safety.get_alert(ctx.session, ctx.tenant, alert_id)
    safety.close(ctx.session, ctx.app_state.audit_sink, ctx.principal, row, body.outcome, body.comment, ctx.now, ctx.correlation_id)
    return safety.view(row, ctx.now)
