"""Retention purge (Appendix A #24).

The periods in `STANDARD_DAYS` are the working rule when `HOMEREACH_RETENTION_DAYS` is unset
(`docs/governance/owner-decisions.md`). An empty value still configures nothing. A class with no period is skipped
and reported as `no_period_configured`. The default mode is a **dry run** that only counts; executing needs an
`approval_ref`. Legal holds (tenant, patient or referral scope) always win. The audit chain, the disclosure log
and the score display log are never purged by this job.

Classes:

* `idempotency_receipt`: receipts whose expiry passed more than N days ago.
* `outbox_event`: events with status done/dead created more than N days ago.
* `closed_referral`: referrals closed more than N days ago, with their appointments, verifications, identity reviews,
  reconciliation findings, score instances, state history, and the source events for that source reference. A referral with any
  experiment assignment or intervention record is skipped (`research_records`): research data follows the ethics decision.
  Patient identity tokens are removed only when no other referral still uses that patient and no hold covers the patient."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from homereach.persistence import models as M

CLASSES = ("idempotency_receipt", "outbox_event", "closed_referral")

# Six calendar years, plus two days so a span that includes two 29 Februaries is not purged early.
SIX_YEARS_DAYS = 6 * 365 + 2

# Working periods (docs/governance/owner-decisions.md). Closed referrals meet the federal floors in
# 42 CFR 484.110(c)(1) (five years after discharge) and 45 CFR 164.530(j)(2) (six years). Copies that are
# not the clinical record are short. A state that requires longer is still an open gate (H0.2).
STANDARD_DAYS: dict[str, int] = {
    "closed_referral": SIX_YEARS_DAYS,
    "idempotency_receipt": 30,
    "outbox_event": 90,
}


def _closed_referral_limit() -> int:
    """2192 unless H0.2 has recorded a longer period. It has not."""
    from homereach.domain.openwork import scope

    recorded = scope()["retention_longer_than_working"]
    if isinstance(recorded, int) and not isinstance(recorded, bool):
        return recorded
    return STANDARD_DAYS["closed_referral"]


def standard_env_value() -> str:
    """The JSON an unset `HOMEREACH_RETENTION_DAYS` stands for. Keys are sorted so the string is stable."""
    return json.dumps(STANDARD_DAYS, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class RetentionPolicy:
    """Days to keep each class. A class absent from `days` is never purged."""

    days: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for k, v in self.days.items():
            if k not in CLASSES:
                raise ValueError(f"unknown retention class: {k}")
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                raise ValueError(f"retention days for {k} must be a whole number of at least 1")
        requested = self.days.get("closed_referral")
        if requested is not None and requested > _closed_referral_limit():
            raise ValueError(
                f"a closed-referral period longer than {_closed_referral_limit()} days is not recorded (H0.2)"
            )

    @staticmethod
    def from_env_value(raw: str | None) -> RetentionPolicy:
        """`HOMEREACH_RETENTION_DAYS='{"outbox_event": 30}'`. Empty or missing means nothing is configured."""
        if not raw:
            return RetentionPolicy()
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("HOMEREACH_RETENTION_DAYS must be a JSON object")
        return RetentionPolicy({str(k): v for k, v in data.items()})


@dataclass
class PurgeReport:
    dry_run: bool
    counts: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)  # class -> reason
    blocked: Counter = field(default_factory=Counter)  # reason -> number of records kept

    def as_dict(self) -> dict:
        return {"dry_run": self.dry_run, "counts": dict(self.counts), "skipped": dict(self.skipped),
                "blocked": dict(self.blocked)}


def active_holds(session: Session, tenant: str) -> list[M.LegalHold]:
    return list(session.execute(select(M.LegalHold).where(
        M.LegalHold.tenant_id == tenant, M.LegalHold.released_at.is_(None))).scalars())


def _cutoff(now: datetime, days: int) -> datetime:
    return now - timedelta(days=days)


def run_purge(session: Session, tenant: str, policy: RetentionPolicy, now: datetime, dry_run: bool = True) -> PurgeReport:
    """Single transaction (the caller commits). In a dry run nothing is written."""
    rep = PurgeReport(dry_run=dry_run)
    holds = active_holds(session, tenant)
    tenant_hold = any(h.scope_kind == "tenant" for h in holds)
    held_patients = {h.scope_ref for h in holds if h.scope_kind == "patient"}
    held_referrals = {h.scope_ref for h in holds if h.scope_kind == "referral"}

    for cls in CLASSES:
        if cls not in policy.days:
            rep.skipped[cls] = "no_period_configured"
    if tenant_hold:
        for cls in policy.days:
            rep.skipped[cls] = "tenant_legal_hold"
        return rep

    if "idempotency_receipt" in policy.days:
        cut = _cutoff(now, policy.days["idempotency_receipt"])
        cond = (M.IdempotencyReceipt.tenant_id == tenant, M.IdempotencyReceipt.expires_at < cut)
        rep.counts["idempotency_receipt"] = session.execute(
            select(func.count()).select_from(M.IdempotencyReceipt).where(*cond)).scalar_one()
        if not dry_run:
            session.execute(delete(M.IdempotencyReceipt).where(*cond))

    if "outbox_event" in policy.days:
        cut = _cutoff(now, policy.days["outbox_event"])
        cond = (M.OutboxEvent.tenant_id == tenant, M.OutboxEvent.status.in_(("done", "dead")), M.OutboxEvent.created_at < cut)
        rep.counts["outbox_event"] = session.execute(select(func.count()).select_from(M.OutboxEvent).where(*cond)).scalar_one()
        if not dry_run:
            session.execute(delete(M.OutboxEvent).where(*cond))

    if "closed_referral" in policy.days:
        _purge_closed_referrals(session, tenant, now, policy.days["closed_referral"], held_patients, held_referrals, rep)
    return rep


def _purge_closed_referrals(session: Session, tenant: str, now: datetime, days: int, held_patients: set[str],
                            held_referrals: set[str], rep: PurgeReport) -> None:
    cand = list(session.execute(select(M.Referral).where(
        M.Referral.tenant_id == tenant, M.Referral.state == "closed",
        M.Referral.state_entered_at < _cutoff(now, days))).scalars())
    research_units = set(session.execute(select(M.ExperimentAssignment.unit_id).where(
        M.ExperimentAssignment.tenant_id == tenant)).scalars()) | set(session.execute(select(M.InterventionLog.unit_id).where(
            M.InterventionLog.tenant_id == tenant)).scalars())
    doomed: list[M.Referral] = []
    for ref in cand:
        if ref.id in held_referrals or ref.patient_ref in held_patients:
            rep.blocked["legal_hold"] += 1
        elif ref.id in research_units:
            rep.blocked["research_records"] += 1
        elif session.execute(select(M.Appointment.id).where(
                M.Appointment.referral_id == ref.id, M.Appointment.state.in_(M.ACTIVE_APPT_STATES))).first():
            rep.blocked["active_appointment"] += 1
        else:
            doomed.append(ref)
    rep.counts["closed_referral"] = len(doomed)
    if not doomed or rep.dry_run:
        return

    ids = [r.id for r in doomed]
    appts = list(session.execute(select(M.Appointment.id).where(M.Appointment.referral_id.in_(ids))).scalars())
    entities = ids + appts
    if appts:
        session.execute(delete(M.ReconciliationFinding).where(M.ReconciliationFinding.appointment_id.in_(appts)))
    session.execute(delete(M.ScoreInstance).where(M.ScoreInstance.referral_id.in_(ids)))
    if appts:
        session.execute(delete(M.Appointment).where(M.Appointment.id.in_(appts)))
    session.execute(delete(M.Verification).where(M.Verification.referral_id.in_(ids)))
    session.execute(delete(M.IdentityReview).where(M.IdentityReview.referral_id.in_(ids)))
    session.execute(delete(M.StateEventRow).where(M.StateEventRow.tenant_id == tenant, M.StateEventRow.entity_id.in_(entities)))
    for ref in doomed:
        session.execute(delete(M.InboundEvent).where(
            M.InboundEvent.tenant_id == tenant, M.InboundEvent.source_system == ref.source_system,
            M.InboundEvent.source_ref == ref.source_ref))
    patients = {r.patient_ref for r in doomed}
    session.execute(delete(M.Referral).where(M.Referral.id.in_(ids)))
    session.flush()
    for p in patients:
        if p in held_patients:
            continue
        if session.execute(select(M.Referral.id).where(M.Referral.tenant_id == tenant, M.Referral.patient_ref == p)).first():
            continue  # the patient still has other referrals
        session.execute(delete(M.PatientIdentity).where(M.PatientIdentity.tenant_id == tenant, M.PatientIdentity.patient_ref == p))
