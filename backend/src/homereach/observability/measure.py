"""Database-derived SLI gauges (OPS-5), refreshed when the metrics endpoint is scraped.

Rules that keep these numbers trustworthy:
- A number that could not be computed is *absent* and `homereach_sli_measured` says 0. It is never reported as a healthy zero.
- Everything is an aggregate across tenants (a count, an age, a maximum). No tenant id, record id or value leaves this module.
- Results are cached, so a scrape interval shorter than the cache does not multiply database work. The expensive checks (drift,
  full audit-chain pass) run on their own, slower, schedule.
- Tenant-scoped tables are read inside a tenant transaction, one tenant at a time, so row-level security stays on.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from homereach.audit import fullpass
from homereach.audit.chain import Checkpoint
from homereach.integration import cdc
from homereach.integration.reports import (
    overdue_identity_reviews,
    overdue_quarantined_events,
    referrals_past_sla,
)
from homereach.persistence import epoch
from homereach.persistence import models as M
from homereach.persistence.access import lapsed_countersignatures, overdue_confirmations, overdue_reviews
from homereach.persistence.db import tenant_session
from homereach.persistence.safety import overdue as overdue_alerts
from homereach.scoring import monitoring as MON

from .metrics import AppMetrics
from .slo import GAPS, SLIS

log = logging.getLogger("homereach")

CACHE_SECONDS = 30.0  # database gauges are recomputed at most this often
DRIFT_SECONDS = 3600.0  # drift needs two windows of scores; hourly is plenty for a daily SLI
FULL_AUDIT_SECONDS = 6 * 3600.0  # the periodic full pass; in between, only new records are verified
UNRECONCILED_AFTER = timedelta(hours=1)
BASELINE_DAYS, RECENT_DAYS = 30, 7  # the same windows as /monitoring/model's defaults


class Measurements:
    def __init__(self, state: Any, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._st = state
        self._mono = monotonic
        self._lock = threading.RLock()
        self._next = 0.0
        self._next_drift = 0.0
        self._next_full_audit = 0.0
        self._checkpoint = Checkpoint()
        self._audit_ever_ran = False
        self._audit_bad: int | None = None
        self._psi: float | None = None

    @property
    def m(self) -> AppMetrics:
        return self._st.metrics

    def scrape(self) -> str:
        """Refresh (if the cache is stale) and render in one step, so a concurrent scrape never sees gauges half rebuilt."""
        with self._lock:
            self.refresh()
            return self.m.registry.render()

    def refresh(self, now: datetime | None = None, *, force: bool = False) -> None:
        with self._lock:
            t = self._mono()
            if not force and t < self._next:
                return
            self._next = t + CACHE_SECONDS
            now = now or self._st.clock()
            measured = dict.fromkeys((s.name for s in SLIS), False)
            measured["api_availability"] = measured["api_latency_p95"] = True  # this process is serving the scrape
            measured["audit_chain_lock_timeout"] = True  # counted in this process as requests wait; no database read
            measured.update(self._operations(now))
            measured.update(self._epoch())
            self._cdc(now)
            measured.update(self._retention())
            measured.update(self._audit(t, now))
            measured.update(self._model(now, t))
            for name, ok in measured.items():
                self.m.sli_measured.set(1.0 if ok and name not in GAPS else 0.0, sli=name)
            self.m.last_collect.set(now.timestamp())

    # ---- queues, reconciliation, ingest freshness ------------------------------------------------------------------
    def _operations(self, now: datetime) -> dict[str, bool]:
        m = self.m
        m.queue_age.clear()
        m.unreconciled.clear()
        m.source_age.clear()
        m.outbox.clear()
        m.break_glass_overdue.clear()
        m.safety_overdue.clear()
        m.suspension_unconfirmed.clear()
        m.countersign_lapsed.clear()
        m.identity_reviews_overdue.clear()
        m.quarantine_overdue.clear()
        m.referrals_past_sla.clear()
        out = {"queue_lag": False, "outbox_dead": False, "unreconciled_reservations": False, "identity_review_overdue": False,
               "inbound_quarantine_overdue": False, "referral_past_sla": False,
               "source_freshness_p95": False, "break_glass_review_overdue": False, "missed_checkout_alerts": False,
               "suspension_unconfirmed_overdue": False, "countersign_lapsed": False}
        try:
            with self._st.session_factory() as s:
                tenants = list(s.execute(select(M.Tenant.id)).scalars())
            by_status: dict[str, int] = {"pending": 0, "processing": 0, "done": 0, "dead": 0}
            oldest_due: datetime | None = None
            unreconciled = 0
            reviews_overdue = 0
            identity_overdue = 0
            quarantine_overdue = 0
            past_sla = 0
            unconfirmed = 0
            lapsed = 0
            safety_overdue = 0
            stalest: datetime | None = None
            for tenant in tenants:
                with tenant_session(self._st.session_factory, tenant) as s:
                    for status, n in s.execute(select(M.OutboxEvent.status, func.count()).where(M.OutboxEvent.tenant_id == tenant)
                                               .group_by(M.OutboxEvent.status)).all():
                        by_status[status] = by_status.get(status, 0) + n
                    due = s.execute(select(func.min(M.OutboxEvent.available_at)).where(
                        M.OutboxEvent.tenant_id == tenant, M.OutboxEvent.status.in_(("pending", "processing")),
                        M.OutboxEvent.available_at <= now)).scalar()
                    oldest_due = min(filter(None, (oldest_due, due)), default=None)
                    unreconciled += s.execute(select(func.count()).select_from(M.Appointment).where(
                        M.Appointment.tenant_id == tenant, M.Appointment.state == "unresolved",
                        M.Appointment.updated_at < now - UNRECONCILED_AFTER)).scalar_one()
                    reviews_overdue += overdue_reviews(s, tenant, now)
                    identity_overdue += overdue_identity_reviews(s, tenant, now)
                    quarantine_overdue += overdue_quarantined_events(s, tenant, now)
                    past_sla += referrals_past_sla(s, tenant, now)
                    unconfirmed += overdue_confirmations(s, tenant, now)
                    lapsed += lapsed_countersignatures(s, tenant, now)
                    safety_overdue += overdue_alerts(s, tenant, now)
                    cur = s.execute(select(func.min(M.IngestCursor.updated_at)).where(M.IngestCursor.tenant_id == tenant)).scalar()
                    stalest = min(filter(None, (stalest, cur)), default=None)
        except Exception as exc:  # the gauges stay absent and the SLIs read as unmeasured
            log.error("sli collection: database read failed (%s)", type(exc).__name__)
            return out
        m.queue_age.set(max(0.0, (now - _aware(oldest_due)).total_seconds()) if oldest_due else 0.0)
        for status, n in by_status.items():
            m.outbox.set(n, status=status)
        m.unreconciled.set(unreconciled)
        m.break_glass_overdue.set(reviews_overdue)
        m.identity_reviews_overdue.set(identity_overdue)
        m.quarantine_overdue.set(quarantine_overdue)
        m.referrals_past_sla.set(past_sla)
        m.suspension_unconfirmed.set(unconfirmed)
        m.countersign_lapsed.set(lapsed)
        m.safety_overdue.set(safety_overdue)
        out["queue_lag"] = out["outbox_dead"] = out["unreconciled_reservations"] = out["break_glass_review_overdue"] = out["missed_checkout_alerts"] = True
        out["identity_review_overdue"] = out["inbound_quarantine_overdue"] = out["referral_past_sla"] = True
        out["suspension_unconfirmed_overdue"] = out["countersign_lapsed"] = True
        if stalest is not None:  # with no ingest source configured there is nothing to be fresh or stale
            m.source_age.set(max(0.0, (now - _aware(stalest)).total_seconds()))
            out["source_freshness_p95"] = True
        return out

    # ---- recovery epoch --------------------------------------------------------------------------------------------
    def _epoch(self) -> dict[str, bool]:
        """Is the database behind what the deployment has used? One row from a table that is not per tenant."""
        m = self.m
        m.epoch_behind.clear()
        m.epoch_stored.clear()
        try:
            with self._st.session_factory() as s:
                status = epoch.check(self._st, epoch.stored_epoch(s))
        except Exception as exc:
            log.error("sli collection: recovery epoch could not be read (%s)", type(exc).__name__)
            return {"recovery_epoch_behind": False}
        m.epoch_behind.set(1.0 if status.behind else 0.0)
        m.epoch_stored.set(status.stored)
        return {"recovery_epoch_behind": True}

    def _cdc(self, now: datetime) -> None:
        """Age of the oldest change the analytical store does not have yet. Unreadable is absent, not a healthy zero."""
        m = self.m
        m.cdc_lag.clear()
        m.cdc_unpublished.clear()
        try:
            with self._st.session_factory() as s:
                tenants = list(s.execute(select(M.Tenant.id)).scalars())
            waiting = 0
            oldest: datetime | None = None
            for tenant in tenants:
                with tenant_session(self._st.session_factory, tenant) as s:
                    count, earliest = cdc.unpublished(s, tenant)
                waiting += count
                if earliest is not None and (oldest is None or earliest < oldest):
                    oldest = earliest
        except Exception as exc:
            log.error("metrics: change feed could not be read (%s)", type(exc).__name__)
            return
        m.cdc_unpublished.set(waiting)
        m.cdc_lag.set(0.0 if oldest is None else max(0.0, (now - _aware(oldest)).total_seconds()))

    # ---- retention purge -------------------------------------------------------------------------------------------
    def _retention(self) -> dict[str, bool]:
        """How many tenants have a latest retention run that failed. Never-run is not a failure: nothing is scheduled yet."""
        from homereach.retention.outcome import failed_tenants

        self.m.retention_failed.clear()
        try:
            with self._st.session_factory() as s:
                failed = failed_tenants(s)
        except Exception as exc:
            log.error("sli collection: retention outcomes could not be read (%s)", type(exc).__name__)
            return {"retention_run_failed": False}
        self.m.retention_failed.set(failed)
        return {"retention_run_failed": True}

    # ---- audit chain -----------------------------------------------------------------------------------------------
    def _audit_job(self, sink: Any, now: datetime) -> dict[str, bool]:
        """`HOMEREACH_AUDIT_FULL_PASS=job`: the scrape never reads the chain from its start. It adopts the position the scheduled job last
        verified (rebuilt from the record at that position, so a record that has since gone missing is a failure) and checks only what
        follows. With no job result, or one older than the maximum age, it verifies nothing and the SLI reads as unmeasured."""
        m = self.m
        m.audit_failures.clear()
        m.audit_verified.clear()
        m.audit_full_pass_age.clear()
        res = None
        try:
            with self._st.session_factory() as s:
                res = fullpass.latest(s)
                if res is None:
                    return {"audit_chain_integrity": self._audit_bad is not None and self._report_failure()}
                m.audit_full_pass_age.set(max(0.0, (now - res.finished_at).total_seconds()))
                if res.bad:
                    if self._audit_bad is None:
                        log.error("audit chain: the scheduled full pass failed at seq %s", res.bad)
                    self._audit_bad = res.bad  # latched, like a failure found here
                elif res.seq > self._checkpoint.seq:
                    cp = sink.checkpoint_at(s, res.seq)
                    if cp is None:  # the record the job verified is gone, or its key is no longer in the ring
                        self._audit_bad = res.seq
                        log.error("audit chain: record %s, verified by the scheduled full pass, is missing or unreadable", res.seq)
                    else:
                        self._checkpoint = cp
                if self._audit_bad is None:
                    bad, cp = sink.verify_since(s, self._checkpoint)
                    if bad is None:
                        self._checkpoint = cp
                    else:
                        self._audit_bad = bad
                        log.error("audit chain verification failed at seq %s", bad)
        except Exception as exc:
            log.error("sli collection: audit verification could not run (%s)", type(exc).__name__)
            if self._audit_bad is None:  # nothing verified this time: say so rather than repeat an old "fine"
                return {"audit_chain_integrity": False}
        max_age = self._st.settings.audit_full_pass_max_age_hours * 3600.0
        if self._audit_bad is None and (res is None or (now - res.finished_at).total_seconds() > max_age):
            return {"audit_chain_integrity": False}  # the job has stopped running: say "not measured", not "fine"
        return {"audit_chain_integrity": self._report_failure()}

    def _report_failure(self) -> bool:
        """Set the integrity gauges from what is latched and verified so far; the SLI is measured."""
        self.m.audit_failures.set(0.0 if self._audit_bad is None else 1.0)
        self.m.audit_verified.set(self._checkpoint.seq)
        return True

    def _audit(self, t: float, now: datetime) -> dict[str, bool]:
        m = self.m
        sink = getattr(self._st, "audit_sink", None)
        if sink is None:
            return {"audit_chain_integrity": False}
        if self._st.settings.audit_full_pass == "job":
            return self._audit_job(sink, now)
        try:
            full = t >= self._next_full_audit
            start = Checkpoint() if full else self._checkpoint
            with self._st.session_factory() as s:
                bad, cp = sink.verify_since(s, start)
            self._audit_ever_ran = True
            if full:
                self._next_full_audit = t + FULL_AUDIT_SECONDS
            if bad is not None:
                self._audit_bad = bad  # latched: a broken chain stays reported until someone has dealt with it and restarted
                log.error("audit chain verification failed at seq %s", bad)
            else:
                self._checkpoint = cp
        except Exception as exc:
            log.error("sli collection: audit verification could not run (%s)", type(exc).__name__)
            m.audit_failures.clear()
            m.audit_verified.clear()
            if self._audit_bad is None:  # nothing verified this time: say so rather than repeat an old "fine"
                return {"audit_chain_integrity": False}
        m.audit_failures.clear()
        m.audit_verified.clear()
        if not self._audit_ever_ran:
            return {"audit_chain_integrity": False}
        m.audit_failures.set(0.0 if self._audit_bad is None else 1.0)
        m.audit_verified.set(self._checkpoint.seq)
        return {"audit_chain_integrity": True}

    # ---- model input drift -----------------------------------------------------------------------------------------
    def _model(self, now: datetime, t: float) -> dict[str, bool]:
        st, m = self._st, self.m
        enabled = bool(st.settings.enable_pilot_prediction) and getattr(st, "model", None) is not None
        if not enabled:
            m.psi_max.clear()
            return {"model_abstention_rate": False, "model_input_drift_psi": False}
        if t >= self._next_drift:
            self._next_drift = t + DRIFT_SECONDS
            self._psi = self._drift(now)
        m.psi_max.clear()
        if self._psi is not None:
            m.psi_max.set(self._psi)
        return {"model_abstention_rate": True, "model_input_drift_psi": self._psi is not None}

    def _drift(self, now: datetime) -> float | None:
        """Largest PSI over every tenant that has enough scores to assess. None if none does (that is a gap, not a clean bill)."""
        st = self._st
        split, start = now - timedelta(days=RECENT_DAYS), now - timedelta(days=RECENT_DAYS + BASELINE_DAYS)
        worst: float | None = None
        try:
            with st.session_factory() as s:
                tenants = list(s.execute(select(M.Tenant.id)).scalars())
            for tenant in tenants:
                with tenant_session(st.session_factory, tenant) as s:
                    def window(lo: datetime, hi: datetime, s=s, tenant=tenant) -> list[dict]:
                        rows = s.execute(select(M.ScoreInstance.features, M.ScoreInstance.probability).where(
                            M.ScoreInstance.tenant_id == tenant, M.ScoreInstance.computed_at >= lo,
                            M.ScoreInstance.computed_at < hi)).all()
                        return [{"features": f, "probability": p} for f, p in rows]

                    report = MON.drift_report(window(start, split), window(split, now + timedelta(seconds=1)), st.model.features)
                if report["status"] != "assessed":
                    continue
                values = [v["psi"] for v in report["features"].values()] + [report["score"]["psi"]]
                worst = max(values + ([worst] if worst is not None else []))
        except Exception as exc:
            log.error("sli collection: drift could not be computed (%s)", type(exc).__name__)
            return None
        return worst


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)
