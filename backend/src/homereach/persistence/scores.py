"""Score-instance lifecycle. A score is immutable and bound to (referral source version, appointment, planned start, cutoff,
feature version, model version). It is invalidated eagerly by cancel / exception / source change hooks and re-checked lazily at
every read, so a hook that is missed can never cause a stale score to be shown.

This module must not import `services` (services calls the invalidation hooks)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .models import Appointment, Referral, ScoreInstance

SCORABLE_APPT_STATES = ("reservation_pending", "source_confirmed")


def _new_id() -> str:
    import uuid
    return f"scr-{uuid.uuid4().hex[:12]}"


def create_score(session: Session, *, ref: Referral, appt: Appointment, cutoff: datetime, features: dict[str, int],
                 probability: float, above: bool, model: Any, requested_by: str, now: datetime, ttl: timedelta,
                 intended_use: str) -> ScoreInstance:
    """Supersedes earlier active scores for the same appointment (one active score per booking)."""
    session.execute(update(ScoreInstance).where(
        ScoreInstance.appointment_id == appt.id, ScoreInstance.status == "active").values(
        status="invalidated", invalidated_at=now, invalidated_reason="superseded"))
    expires = min(now + ttl, appt.start, model.expires_at)
    s = ScoreInstance(
        id=_new_id(), tenant_id=ref.tenant_id, referral_id=ref.id, referral_version=ref.version,
        source_version=ref.source_version, appointment_id=appt.id, planned_start=appt.start, cutoff=cutoff,
        feature_version=model.feature_version, model_version=model.model_version, model_digest=model.digest,
        intended_use=intended_use, features=dict(features), probability=round(probability, 6), above_operating_point=above,
        computed_at=now, expires_at=expires, status="active", requested_by=requested_by)
    session.add(s)
    return s


def invalidate_for_appointment(session: Session, appointment_id: str, reason: str, now: datetime) -> int:
    res = session.execute(update(ScoreInstance).where(
        ScoreInstance.appointment_id == appointment_id, ScoreInstance.status == "active").values(
        status="invalidated", invalidated_at=now, invalidated_reason=reason))
    return res.rowcount or 0


def invalidate_for_referral(session: Session, referral_id: str, reason: str, now: datetime) -> int:
    res = session.execute(update(ScoreInstance).where(
        ScoreInstance.referral_id == referral_id, ScoreInstance.status == "active").values(
        status="invalidated", invalidated_at=now, invalidated_reason=reason))
    return res.rowcount or 0


def invalidation_reason(session: Session, s: ScoreInstance, now: datetime, model: Any | None) -> str | None:
    """None if the score may still be used; otherwise the reason it may not."""
    if s.status != "active":
        return s.invalidated_reason or "invalidated"
    ref = session.get(Referral, s.referral_id)
    appt = session.get(Appointment, s.appointment_id)
    if ref is None or appt is None:
        return "record_missing"
    if ref.source_version != s.source_version:
        return "source_correction"
    if appt.state not in SCORABLE_APPT_STATES:
        return "appointment_" + appt.state
    if appt.start != s.planned_start:
        return "rescheduled"
    if model is None or model.digest != s.model_digest:
        return "model_replaced"
    if model.feature_version != s.feature_version:
        return "feature_version_changed"
    if now >= s.expires_at:
        return "expired"
    return None


def latest_for_referral(session: Session, tenant_id: str, referral_id: str) -> ScoreInstance | None:
    return session.execute(select(ScoreInstance).where(
        ScoreInstance.tenant_id == tenant_id, ScoreInstance.referral_id == referral_id)
        .order_by(ScoreInstance.computed_at.desc(), ScoreInstance.id.desc()).limit(1)).scalars().first()
