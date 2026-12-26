"""Background jobs. Each job runs under a signed, expiring JobClaim for ONE command and is authorized by the same matrix as the
API; an altered, expired or wrong-command claim is denied (and the denial audited) before any side effect. Every remote call is
keyed by an idempotency key, so a crash between the remote call and our commit is safe to retry."""

from __future__ import annotations

import logging
from dataclasses import dataclass, fields
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from homereach.domain.errors import DomainError, ProblemCode
from homereach.persistence import disclosures, epoch, safety
from homereach.persistence import services as svc
from homereach.persistence.audit_sink import SqlAuditSink
from homereach.persistence.db import tenant_session
from homereach.persistence.models import Appointment, OutboxEvent, ReconciliationFinding, Referral
from homereach.policy import matrix as PM
from homereach.retention.purge import RetentionPolicy, run_purge
from homereach.security.keyring import BaseRing

from . import cdc, evidence, notices
from .ingest import IngestResult, ingest_batch
from .ports import NoticePort, SchedulerPort, SourceAdapter

MAX_WRITEBACK_ATTEMPTS = 5
log = logging.getLogger("homereach.jobs")


@dataclass(frozen=True)
class JobContext:
    factory: sessionmaker[Session]
    sink: SqlAuditSink
    claim_key: bytes | BaseRing  # a key ring in deployment; a single key in tests
    now: datetime
    correlation_id: str
    min_epoch: int = 0  # current recovery epoch; claims issued under an older one are refused


def _authorize(ctx: JobContext, claim: PM.JobClaim, action: str) -> PM.Principal:
    with ctx.factory() as es:  # deployment-wide value; the configured `min_epoch` can only raise it
        min_epoch = epoch.effective_epoch(es, ctx.min_epoch)
    try:
        principal = PM.principal_from_claim(claim, ctx.claim_key, ctx.now, min_epoch)
        PM.authorize(principal, action, None, PM.OPERATIONS, ctx.now, ctx.correlation_id)
    except DomainError as e:
        with tenant_session(ctx.factory, claim.tenant_id) as s:  # denial survives; nothing else was touched
            ctx.sink.append(s, kind="auth", actor=f"job:{claim.job_id}", tenant=claim.tenant_id, action=action,
                            purpose=PM.OPERATIONS, result=e.details.get("audit", {}).get("result", "deny:claim"),
                            correlation_id=ctx.correlation_id)
        raise
    with tenant_session(ctx.factory, claim.tenant_id) as s:
        ctx.sink.append(s, kind="job", actor=principal.subject, tenant=claim.tenant_id, action=action,
                        purpose=PM.OPERATIONS, result="allow", correlation_id=ctx.correlation_id)
    return principal


# ---- ingestion ---------------------------------------------------------------------------------
def run_ingest(ctx: JobContext, claim: PM.JobClaim, adapter: SourceAdapter, intake_team: list[str], limit: int = 50) -> IngestResult:
    _authorize(ctx, claim, "job.ingest_source_event")
    with tenant_session(ctx.factory, claim.tenant_id) as s:  # one transaction: events + effects + cursor, or nothing
        return ingest_batch(s, adapter, claim.tenant_id, ctx.now, ctx.correlation_id, intake_team, limit)


# ---- writeback ---------------------------------------------------------------------------------
@dataclass
class WritebackReport:
    confirmed: int = 0
    rejected: int = 0
    retried: int = 0
    escalated: int = 0
    skipped: int = 0
    released: int = 0  # cancelled or replaced visits the source has let go

    def add(self, other: WritebackReport) -> None:
        for f in fields(self):
            setattr(self, f.name, getattr(self, f.name) + getattr(other, f.name))


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(900, 30 * 2 ** attempts))


def run_writebacks(ctx: JobContext, claim: PM.JobClaim, scheduler: SchedulerPort, batch: int = 20) -> WritebackReport:
    """Tell the source about ended visits and then about new ones, so a visit moved within its own time finds that time free."""
    principal = _authorize(ctx, claim, "job.writeback_schedule")
    actor = principal.subject
    rep = WritebackReport()
    for topic, work in (("schedule.cancel_source", _cancel_one), ("schedule.writeback", _write_one)):
        with tenant_session(ctx.factory, claim.tenant_id) as s:
            ids = list(s.execute(select(OutboxEvent.id).where(
                OutboxEvent.tenant_id == claim.tenant_id, OutboxEvent.topic == topic,
                OutboxEvent.status == "pending", OutboxEvent.available_at <= ctx.now).order_by(OutboxEvent.created_at).limit(batch)
            ).scalars())
        for oid in ids:
            one = WritebackReport()
            _log_disclosure(ctx, claim.tenant_id, oid, disclosures.SCHEDULER, actor)
            try:
                with tenant_session(ctx.factory, claim.tenant_id) as s:  # one transaction per event
                    work(ctx, s, oid, actor, scheduler, one)
            except StaleDataError:
                # A person changed the visit while the scheduler was answering. Their change stands and nothing of this attempt is kept.
                # The event is still pending, so the next pass looks at the visit as it is by then.
                one = WritebackReport(skipped=1)
            rep.add(one)
    return rep


def _log_disclosure(ctx: JobContext, tenant_id: str, oid: str, to: str, actor: str) -> None:
    """Commit the disclosure entry before anything is sent, so a crash after the remote call cannot leave a disclosure unrecorded. If this
    fails, nothing is sent. An event that will not be sent, because the visit has changed since, is left out."""
    try:
        with tenant_session(ctx.factory, tenant_id) as s:
            ev = s.get(OutboxEvent, oid)
            appt = s.get(Appointment, ev.payload["appointment_id"]) if ev is not None and ev.status == "pending" else None
            ref = s.get(Referral, appt.referral_id) if appt is not None else None
            if ev is None or appt is None or ref is None:
                return
            if (ev.topic == "schedule.writeback" and appt.state != "reservation_pending") or (
                    ev.topic == "schedule.cancel_source" and not appt.awaiting_source_release):
                return
            disclosures.record_once(s, f"dl-{ev.id}", tenant_id=tenant_id, patient_ref=ref.patient_ref, disclosed_to=to,
                                    purpose=PM.TREATMENT, by=actor, at=ctx.now)
    except IntegrityError:
        log.info("the disclosure entry was already written by another worker")


def _take(s: Session, *where) -> OutboxEvent | None:
    """The event, locked until this transaction ends, or None when another worker is busy with it (the lock is PostgreSQL only)."""
    return s.execute(select(OutboxEvent).where(*where).with_for_update(skip_locked=True)).scalars().first()


def _retry(ctx: JobContext, ev: OutboxEvent, reason: str, rep: WritebackReport) -> bool:
    """Count a failed attempt. True when it was the last one: the event is dead and a person has to look."""
    ev.attempts += 1
    ev.last_error = (reason or "unavailable")[:300]
    if ev.attempts >= MAX_WRITEBACK_ATTEMPTS:
        ev.status = "dead"
        rep.escalated += 1
        return True
    ev.available_at = ctx.now + _backoff(ev.attempts)
    rep.retried += 1
    return False


def _cancel_one(ctx: JobContext, s: Session, oid: str, actor: str, scheduler: SchedulerPort, rep: WritebackReport) -> None:
    ev = _take(s, OutboxEvent.id == oid, OutboxEvent.status == "pending")
    if ev is None:
        rep.skipped += 1
        return
    appt = s.get(Appointment, ev.payload["appointment_id"])
    if appt is None or not appt.awaiting_source_release:
        ev.status, ev.last_error = "done", "nothing is held at the source"
        rep.skipped += 1
        return
    booking = (OutboxEvent.tenant_id == appt.tenant_id, OutboxEvent.idempotency_key == svc.booking_key(appt.id))
    if s.execute(select(OutboxEvent.id).where(*booking)).first() and _take(s, *booking) is None:
        rep.skipped += 1  # another worker is asking the source to book this visit now; cancelling first would miss that booking
        return
    res = scheduler.cancel(ev.idempotency_key, {
        "booking_key": svc.booking_key(appt.id), "appointment_id": appt.id, "external_id": appt.external_id})
    if res.status in ("cancelled", "absent"):
        svc.release_at_source(appt, ctx.now)
        evidence.put(s, appt.tenant_id, "appointment", appt.id, {
            "appointment_id": appt.id, "kind": f"source_{res.status}", "external_id": appt.external_id}, actor, ctx.now)
        ev.status = "done"
        rep.released += 1
    elif res.status == "rejected":  # the time stays held; the reconcile job frees it once the booking is gone from the source
        ev.status, ev.last_error = "dead", (res.reason or "rejected")[:300]
        rep.escalated += 1
    else:
        _retry(ctx, ev, res.reason, rep)


def _write_one(ctx: JobContext, s: Session, oid: str, actor: str, scheduler: SchedulerPort, rep: WritebackReport) -> None:
    ev = _take(s, OutboxEvent.id == oid, OutboxEvent.status == "pending")
    if ev is None:
        rep.skipped += 1
        return
    appt = s.get(Appointment, ev.payload["appointment_id"])
    if appt is None or appt.state != "reservation_pending":
        ev.status, ev.last_error = "done", "appointment no longer pending; reconciliation owns the outcome"
        rep.skipped += 1
        return
    ref = s.get(Referral, appt.referral_id)
    res = scheduler.writeback(ev.idempotency_key, {
        "appointment_id": appt.id, "source_ref": ref.source_ref if ref else "", "clinician_id": appt.clinician_id,
        "start": appt.start.isoformat(), "end": appt.end.isoformat(), "timezone": appt.tz})
    if res.status == "confirmed" and res.external_id and res.source_version is not None:
        svc.confirm_appointment(s, appt, external_id=res.external_id, source_version=res.source_version,
                                actor=actor, now=ctx.now, correlation_id=ev.correlation_id)
        evidence.put(s, appt.tenant_id, "appointment", appt.id, {
            "appointment_id": appt.id, "kind": "writeback_confirmed", "external_id": res.external_id,
            "source_version": res.source_version,
        }, actor, ctx.now)
        ev.status = "done"
        rep.confirmed += 1
    elif res.status == "rejected":
        evidence.put(s, appt.tenant_id, "appointment", appt.id, {
            "appointment_id": appt.id, "kind": "writeback_rejected",
        }, actor, ctx.now)
        svc.reject_booking(s, appt, reason=(res.reason or "rejected by source")[:500], actor=actor, now=ctx.now,
                           correlation_id=ev.correlation_id)
        ev.status, ev.last_error = "done", (res.reason or "rejected")[:300]
        rep.rejected += 1
    elif _retry(ctx, ev, res.reason, rep):  # transient / outcome unknown, and that was the last attempt
        svc.raise_appointment_exception(
            s, appt, {"writeback": "outcome unknown after retries"},
            {"appointment_start": appt.start.isoformat(), "attempts": ev.attempts}, actor, ctx.now,
            "source writeback exhausted retries; remote outcome unknown", ev.correlation_id)


# ---- lease expiry and reconciliation -----------------------------------------------------------
def expire_leases(ctx: JobContext, claim: PM.JobClaim) -> int:
    """A lapsed lease never auto-releases capacity: the appointment becomes `unresolved` and a human-owned task is created."""
    principal = _authorize(ctx, claim, "job.reconcile")
    n = 0
    with tenant_session(ctx.factory, claim.tenant_id) as s:
        rows = s.execute(select(Appointment).where(
            Appointment.tenant_id == claim.tenant_id, Appointment.state == "reservation_pending",
            Appointment.lease_expires_at <= ctx.now)).scalars().all()
        for appt in rows:
            if svc.raise_appointment_exception(
                    s, appt, {"lease": "expired without source acknowledgement"},
                    {"appointment_start": appt.start.isoformat(), "lease_expires_at": appt.lease_expires_at.isoformat()},
                    principal.subject, ctx.now, "reservation lease elapsed; capacity stays held pending reconciliation",
                    ctx.correlation_id):
                n += 1
    return n


def run_reconcile(ctx: JobContext, claim: PM.JobClaim, scheduler: SchedulerPort) -> dict[str, int]:
    """Ask the authoritative scheduler what actually happened; record a finding. Humans resolve; an unresolved visit is never released
    here. A visit a person already ended is: its time is freed when the source no longer has the booking."""
    principal = _authorize(ctx, claim, "job.reconcile")
    out = {"remote_found": 0, "remote_absent": 0, "still_unknown": 0, "unchanged": 0, "released": 0}
    with tenant_session(ctx.factory, claim.tenant_id) as s:
        in_progress = select(OutboxEvent.payload["appointment_id"].as_string()).where(
            OutboxEvent.tenant_id == claim.tenant_id, OutboxEvent.topic == "schedule.cancel_source", OutboxEvent.status == "pending")
        for appt in s.execute(select(Appointment).where(
                Appointment.tenant_id == claim.tenant_id, or_(
                    Appointment.state == "unresolved",
                    and_(Appointment.awaiting_source_release, Appointment.id.not_in(in_progress))))).scalars().all():
            res = scheduler.lookup(svc.booking_key(appt.id))
            kind = {"found": "remote_found", "absent": "remote_absent"}.get(res.status, "still_unknown")
            if appt.awaiting_source_release and kind == "remote_absent":
                svc.release_at_source(appt, ctx.now)
                asked = s.execute(select(OutboxEvent).where(
                    OutboxEvent.tenant_id == appt.tenant_id, OutboxEvent.idempotency_key == svc.source_cancel_key(appt.id))).scalars().first()
                if asked is not None:  # no longer a failure that someone has to look at
                    asked.status = "done"
                out["released"] += 1
            last = s.execute(select(ReconciliationFinding).where(ReconciliationFinding.appointment_id == appt.id)
                             .order_by(ReconciliationFinding.created_at.desc(), ReconciliationFinding.id.desc()).limit(1)
                             ).scalars().first()
            if last is not None and last.kind == kind and last.detail.get("external_id") == res.external_id:
                out["unchanged"] += 1
                continue
            s.add(ReconciliationFinding(id=svc.new_id("rf"), tenant_id=appt.tenant_id, appointment_id=appt.id, kind=kind,
                                        detail={"external_id": res.external_id, "source_version": res.source_version},
                                        created_at=ctx.now))
            body = {"appointment_id": appt.id, "kind": kind}
            if res.external_id:
                body["external_id"] = res.external_id
            evidence.put(s, appt.tenant_id, "appointment", appt.id, body, principal.subject, ctx.now)
            out[kind] += 1
    return out


def run_publish(ctx: JobContext, claim: PM.JobClaim, batch: int = 100) -> int:
    """Copy the change feed into the analytical store. Scheduling tables are read only to attach identifiers."""
    _authorize(ctx, claim, "job.publish_analytical")
    with tenant_session(ctx.factory, claim.tenant_id) as s:
        return cdc.publish(s, claim.tenant_id, ctx.now, batch)


def run_notices(ctx: JobContext, claim: PM.JobClaim, notifier: NoticePort, batch: int = 20) -> dict[str, int]:
    """Deliver confirmation, reschedule and cancellation notices. A delivered notice is not an acknowledgement."""
    actor = _authorize(ctx, claim, "job.send_notice").subject
    with tenant_session(ctx.factory, claim.tenant_id) as s:
        ids = list(s.execute(select(OutboxEvent.id).where(
            OutboxEvent.tenant_id == claim.tenant_id, OutboxEvent.topic.in_(("schedule.notify", "schedule.cancel")),
            OutboxEvent.status == "pending", OutboxEvent.available_at <= ctx.now).order_by(OutboxEvent.created_at).limit(batch)
        ).scalars())
    counts = {"delivered": 0, "failed": 0, "suppressed": 0, "skipped": 0}
    for oid in ids:
        _log_disclosure(ctx, claim.tenant_id, oid, disclosures.NOTICE_SERVICE, actor)
        with tenant_session(ctx.factory, claim.tenant_id) as s:
            ev = s.get(OutboxEvent, oid)
            if ev is None:
                continue
            kind = str(ev.payload.get("kind") or ("cancellation" if ev.topic == "schedule.cancel" else "confirmation"))
            if kind not in notices.KINDS:
                ev.status, ev.last_error = "dead", "unknown notice kind"
                counts["skipped"] += 1
                continue
            change_seq = int(ev.payload.get("change_seq") or 1)
            row = notices.open_notice(s, claim.tenant_id, ev.payload["appointment_id"], change_seq, kind, ctx.now)
            if row.delivery_status == "not_sent":
                status = notifier.deliver(ev.idempotency_key, {
                    "appointment_id": row.appointment_id, "change_seq": row.change_seq, "kind": row.kind,
                })
                notices.apply_delivery(row, status, ctx.now)
                notices.capture_delivery(s, row, ctx.now)
                counts[status] = counts.get(status, 0) + 1
            else:
                counts["skipped"] += 1
            ev.status = "done"
    return counts


# ---- lone-worker alerts ------------------------------------------------------------------------
def run_safety(ctx: JobContext, claim: PM.JobClaim) -> dict[str, int]:
    """Record alerts that are due. A second pass does not add another alert for the same visit. Nothing is paged."""
    _authorize(ctx, claim, "job.raise_safety")
    with tenant_session(ctx.factory, claim.tenant_id) as s:
        raised = safety.raise_due(s, ctx.sink, claim.tenant_id, ctx.now, ctx.correlation_id)
    return {"raised": len(raised)}


# ---- retention purge ---------------------------------------------------------------------------
def run_retention(ctx: JobContext, claim: PM.JobClaim, policy: RetentionPolicy, dry_run: bool = True,
                  approval_ref: str | None = None) -> dict:
    """Dry run by default. Executing requires pproval_ref, the reference of the compliance approval of the periods in policy.
    Legal holds always win. The audit entry carries counts and reasons only, never identifiers."""
    principal = _authorize(ctx, claim, "job.purge")
    if not dry_run and (approval_ref is None or len(approval_ref.strip()) < 4):
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "purging requires the approval reference for the retention periods")
    with tenant_session(ctx.factory, claim.tenant_id) as s:
        rep = run_purge(s, claim.tenant_id, policy, ctx.now, dry_run=dry_run)
        ctx.sink.append(s, kind="purge", actor=principal.subject, tenant=claim.tenant_id, action="job.purge",
                        purpose=PM.OPERATIONS, result="dry_run" if dry_run else "executed", correlation_id=ctx.correlation_id,
                        details={**rep.as_dict(), "approval_ref": approval_ref, "periods": dict(policy.days)})
    return rep.as_dict()
