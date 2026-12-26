"""PostgreSQL-only guarantees: row-level security, no-double-booking exclusion, and the booking path on PG.
Skipped unless HOMEREACH_TEST_PG_URL is set (CI provides a postgres service)."""

from __future__ import annotations

import os
from datetime import date, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from homereach.persistence import models as M

from .apihelp import Env

PG_URL = os.environ.get("HOMEREACH_TEST_PG_URL")
pytestmark = pytest.mark.skipif(not PG_URL, reason="HOMEREACH_TEST_PG_URL not set")

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture()
def pg():
    engine = create_engine(PG_URL)
    with engine.begin() as c:
        c.exec_driver_sql("DROP SCHEMA public CASCADE")
        c.exec_driver_sql("CREATE SCHEMA public")
    os.environ["HOMEREACH_DATABASE_URL"] = PG_URL
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    command.upgrade(cfg, "head")
    yield engine
    engine.dispose()


def _app_role(engine) -> None:
    """RLS does not apply to superusers/owners bypassing it, so assert policies through a plain role."""
    with engine.begin() as c:
        c.exec_driver_sql(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='app_rls') "
            "THEN CREATE ROLE app_rls NOLOGIN; END IF; END $$")
        c.exec_driver_sql("GRANT USAGE ON SCHEMA public TO app_rls")
        c.exec_driver_sql("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_rls")
        c.exec_driver_sql("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_rls")


def test_booking_flow_works_on_postgres(pg):
    e = Env(url=PG_URL)
    e.init()
    slot = e.first_slot("S-101", "C-1")
    r = e.book("S-101", slot)
    assert r.status_code == 202, r.text
    assert r.json()["appointment"]["state"] == "reservation_pending"
    with e.session() as s:
        assert e.app.state.audit_sink.verify(s) is None


def test_row_level_security_isolates_tenants(pg):
    e = Env(url=PG_URL)
    e.init()
    _app_role(pg)
    with pg.begin() as c:
        c.exec_driver_sql("SET LOCAL ROLE app_rls")
        c.exec_driver_sql("SELECT set_config('app.tenant_id', 't1', true)")
        assert c.execute(text("SELECT count(*) FROM referral")).scalar() >= 10
    with pg.begin() as c:
        c.exec_driver_sql("SET LOCAL ROLE app_rls")
        c.exec_driver_sql("SELECT set_config('app.tenant_id', 't2', true)")
        assert c.execute(text("SELECT count(*) FROM referral")).scalar() == 0
    with pg.begin() as c:  # no tenant context at all sees nothing
        c.exec_driver_sql("SET LOCAL ROLE app_rls")
        assert c.execute(text("SELECT count(*) FROM referral")).scalar() == 0
    with Session(pg) as s:  # cannot write another tenant's rows
        s.execute(text("SET LOCAL ROLE app_rls"))
        s.execute(text("SELECT set_config('app.tenant_id', 't2', true)"))
        s.add(M.Clinician(id="X", tenant_id="t1", user_subject="x", license_state="NY", license_ref="r",
                          license_expires=date(2030, 1, 1), license_verified=date(2026, 1, 1)))
        with pytest.raises(DBAPIError):
            s.flush()
        s.rollback()


def test_exclusion_constraint_blocks_overlapping_active_appointments(pg):
    e = Env(url=PG_URL)
    e.init()
    slot = e.first_slot("S-101", "C-1")
    assert e.book("S-101", slot).status_code == 202
    with e.session() as s:
        base = s.query(M.Appointment).one()
        clash = M.Appointment(
            id="A-clash", tenant_id=base.tenant_id, referral_id="S-102", clinician_id=base.clinician_id,
            start=base.start + timedelta(minutes=15), end=base.end + timedelta(minutes=15), state="reservation_pending",
            referral_version_at_booking=1)
        s.add(clash)
        with pytest.raises(IntegrityError):
            s.flush()
        s.rollback()
        # a cancelled appointment no longer holds the slot, so the same window is allowed
        ok = M.Appointment(
            id="A-ok", tenant_id=base.tenant_id, referral_id="S-102", clinician_id=base.clinician_id,
            start=base.start, end=base.end, state="cancelled_patient", referral_version_at_booking=1)
        s.add(ok)
        s.flush()


def test_ingest_writeback_and_rls_on_integration_tables(pg):
    from homereach.integration.fakes import FakeScheduler, FakeSource
    from homereach.integration.jobs import run_ingest, run_writebacks

    from .test_integration import TEAM, claim, event, jc

    e = Env(url=PG_URL)
    e.init()
    src = FakeSource()
    src.publish(event("SR-PG-1"))
    src.publish(event("SR-PG-1", 2, priority=1))
    assert run_ingest(jc(e), claim("job.ingest_source_event"), src, TEAM).applied == 2
    slot = e.first_slot("S-101", "C-1")
    assert e.book("S-101", slot).status_code == 202
    assert run_writebacks(jc(e), claim("job.writeback_schedule"), FakeScheduler()).confirmed == 1

    _app_role(pg)
    with pg.begin() as c:
        c.exec_driver_sql("SET LOCAL ROLE app_rls")
        c.exec_driver_sql("SELECT set_config('app.tenant_id', 't1', true)")
        assert c.execute(text("SELECT count(*) FROM inbound_event")).scalar() == 2
    with pg.begin() as c:
        c.exec_driver_sql("SET LOCAL ROLE app_rls")
        c.exec_driver_sql("SELECT set_config('app.tenant_id', 't2', true)")
        for table in ("inbound_event", "patient_identity", "ingest_cursor", "identity_review", "reconciliation_finding"):
            assert c.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0


def test_scoring_tables_have_forced_row_level_security(pg):
    with pg.connect() as c:
        rows = c.exec_driver_sql(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname IN "
            "('score_instance','experiment_def','experiment_assignment','intervention_log')").all()
    assert len(rows) == 4 and all(r[1] and r[2] for r in rows), rows


def test_access_governance_works_on_postgres_and_its_tables_are_row_level_secured(pg):
    tables = ("access_subject", "access_grant", "access_attestation")
    with pg.connect() as c:
        rows = c.exec_driver_sql(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname IN "
            "('access_subject','access_grant','access_attestation')").all()
    assert len(rows) == 3 and all(r[1] and r[2] for r in rows), rows
    e = Env(url=PG_URL)
    e.init()
    reason = "Patient is unreachable and the on-call supervisor needs the referral to coordinate."
    made = e.call("POST", "/access/break-glass", "ops", json={"reason": reason, "minutes": 30})
    assert made.status_code == 201, made.text
    assert e.call("GET", "/referrals/S-101", "ops").status_code == 200
    report = e.call("GET", "/access/review-report", "tadmin").json()
    assert report["break_glass"][0]["use_count"] == 1 and report["break_glass"][0]["uses"]
    assert e.call("POST", "/access/subjects/coord-1/suspend", "tadmin", json={"reason": "left the team"}).status_code == 200
    assert e.call("GET", "/referrals/S-101", "coord").status_code == 401  # session revoked
    _app_role(pg)
    for tenant, expect_rows in (("t1", True), ("t2", False), (None, False)):
        for table in tables[:2]:
            with pg.begin() as c:
                c.exec_driver_sql("SET LOCAL ROLE app_rls")
                if tenant:
                    c.exec_driver_sql(f"SELECT set_config('app.tenant_id', '{tenant}', true)")
                n = c.execute(text(f"SELECT count(*) FROM {table}")).scalar()
            assert (n > 0) == expect_rows, (table, tenant, n)


def test_dual_control_for_suspending_and_signing_off_works_on_postgres(pg):
    from datetime import timedelta

    from homereach.persistence import access

    from .test_metrics import sample

    e = Env(url=PG_URL, metrics_token="metrics-token-for-tests")
    e.init()
    assert e.call("POST", "/access/subjects/coord-1/suspend", "tadmin", json={"reason": "left the team"}).status_code == 200
    body = {"confirm_distinct_person": True}
    assert e.call("POST", "/access/subjects/coord-1/suspend/confirm", "tadmin", json=body).status_code == 403  # the suspender
    e.now += access.SUSPEND_CONFIRM_WITHIN + timedelta(hours=1)
    e.app.state.measurements.refresh(force=True)
    scraped = e.client.get("/metrics", headers={"authorization": "Bearer metrics-token-for-tests"}).text
    assert sample(scraped, "homereach_suspensions_unconfirmed_overdue") == 1  # read per tenant under row-level security
    assert sample(scraped, "homereach_sli_measured", sli="suspension_unconfirmed_overdue") == 1
    report = e.call("GET", "/access/review-report", "priv").json()
    assert report["totals"]["suspensions_unconfirmed_overdue"] == 1
    digest = report["digest"]
    blocked = e.call("POST", "/access/attestations", "tadmin", json={"report_digest": digest})
    assert blocked.status_code == 409  # an overdue confirmation blocks the sign-off
    assert e.call("POST", "/access/subjects/coord-1/suspend/confirm", "priv", json=body).status_code == 200

    digest = e.call("GET", "/access/review-report", "tadmin").json()["digest"]
    first = e.call("POST", "/access/attestations", "tadmin", json={"report_digest": digest})
    assert first.status_code == 201 and first.json()["state"] == "pending_countersignature"
    assert e.call("GET", "/access/review-report", "tadmin").json()["attestation"]["last_attested_at"] is None
    digest = e.call("GET", "/access/review-report", "priv").json()["digest"]
    done = e.call("POST", f"/access/attestations/{first.json()['id']}/countersign", "priv",
                  json={"report_digest": digest, **body})
    assert done.status_code == 200, done.text
    att = e.call("GET", "/access/review-report", "tadmin").json()["attestation"]
    assert att["last_countersigned_by"] == "priv-1" and att["overdue"] is False and att["pending"] is None
    with e.session() as s:
        assert e.app.state.audit_sink.verify(s) is None

    _app_role(pg)
    for tenant, expect_rows in (("t1", True), ("t2", False), (None, False)):
        with pg.begin() as c:
            c.exec_driver_sql("SET LOCAL ROLE app_rls")
            if tenant:
                c.exec_driver_sql(f"SELECT set_config('app.tenant_id', '{tenant}', true)")
            n = c.execute(text("SELECT count(*) FROM access_attestation WHERE countersigned_by IS NOT NULL")).scalar()
        assert (n > 0) == expect_rows, (tenant, n)


def test_shared_rate_limit_holds_across_instances_atomically_and_under_row_level_security(pg):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime

    from homereach.persistence.ratelimit import database_limiter

    with pg.connect() as c:
        row = c.exec_driver_sql("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname='rate_window'").one()
    assert tuple(row) == (True, True)

    # Two API instances over one database share one budget (the roadmap's done-when for OPS-4).
    a, b = Env(url=PG_URL), Env(url=PG_URL)
    assert a.app.state.limiter is not b.app.state.limiter and a.settings.effective_rate_limit_store == "database"
    a.init()
    slot = a.first_slot("S-101", "C-1")
    first = [a.book("S-105", slot, version=1).status_code for _ in range(20)]
    second = [b.book("S-105", slot, version=1).status_code for _ in range(11)]
    assert first == [409] * 20 and second[:10] == [409] * 10 and second[10] == 429

    # Racing on the last slots: exactly the limit gets through, however many instances and threads ask at once.
    fixed = datetime(2026, 10, 19, 14, 0, 30, tzinfo=UTC)
    engines = [create_engine(PG_URL) for _ in range(2)]
    limiters = [database_limiter(e, lambda: fixed) for e in engines]
    try:
        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(lambda i: limiters[i % 2].check("t1", "racer", "commands", 30), range(80)))
    finally:
        for e in engines:
            e.dispose()
    assert sum(r is None for r in results) == 30

    # Row-level security: a tenant sees only its own counts.
    _app_role(pg)
    for tenant, expect_rows in (("t1", True), ("t2", False), (None, False)):
        with pg.begin() as c:
            c.exec_driver_sql("SET LOCAL ROLE app_rls")
            if tenant:
                c.exec_driver_sql(f"SELECT set_config('app.tenant_id', '{tenant}', true)")
            n = c.execute(text("SELECT count(*) FROM rate_window")).scalar()
        assert (n > 0) == expect_rows, (tenant, n)


def test_lone_worker_alerts_work_on_postgres_and_are_row_level_secured(pg):
    from datetime import timedelta

    from .test_safety_alerts import GRACE, alerts, checked_in

    with pg.connect() as c:
        row = c.exec_driver_sql("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname='safety_alert'").one()
    assert tuple(row) == (True, True)
    e = Env(url=PG_URL)
    e.init()
    visit = checked_in(e)
    e.now = visit["end"] + GRACE + timedelta(minutes=1)
    (a,) = alerts(e)
    assert [x["id"] for x in alerts(e)] == [a["id"]]  # looking again raises nothing new
    assert e.call("POST", f"/safety/alerts/{a['id']}/close", "oncall", json={"outcome": "safe"}).status_code == 200
    _app_role(pg)
    for tenant, expect_rows in (("t1", True), ("t2", False), (None, False)):
        with pg.begin() as c:
            c.exec_driver_sql("SET LOCAL ROLE app_rls")
            if tenant:
                c.exec_driver_sql(f"SELECT set_config('app.tenant_id', '{tenant}', true)")
            n = c.execute(text("SELECT count(*) FROM safety_alert")).scalar()
        assert (n > 0) == expect_rows, (tenant, n)


def test_recovery_epoch_advances_on_postgres_and_is_not_a_tenant_table(pg):
    e = Env(url=PG_URL)
    e.init()
    r = e.call("POST", "/system/recovery-epoch/advance", "admin", json={"expected_epoch": 0, "rationale": "pg check"})
    assert r.status_code == 200 and r.json()["stored"] == 1
    assert e.call("POST", "/system/recovery-epoch/advance", "admin", json={"expected_epoch": 0, "rationale": "x"}).status_code == 409
    with pg.connect() as c:
        cols = {row[0] for row in c.exec_driver_sql(
            "SELECT column_name FROM information_schema.columns WHERE table_name='system_state'")}
        assert "tenant_id" not in cols
        assert c.exec_driver_sql("SELECT value FROM system_state WHERE key='recovery_epoch'").scalar() == 1


def test_session_revocation_is_deployment_wide_and_not_row_level_secured(pg):
    with pg.connect() as c:
        row = c.exec_driver_sql(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname='session_revocation'").one()
        cols = {name for (name,) in c.exec_driver_sql(
            "SELECT column_name FROM information_schema.columns WHERE table_name='session_revocation'")}
    assert row == (False, False)
    assert "tenant_id" not in cols and {"kind", "value", "expires_at"} <= cols


def test_scheduled_full_audit_pass_stores_its_result_and_the_scrape_starts_from_it_on_postgres(pg):
    from homereach.audit import fullpass

    from .test_metrics import sample

    e = Env(url=PG_URL, metrics_token="metrics-token-for-tests", audit_full_pass="job")
    e.init()
    assert e.book("S-101", e.first_slot("S-101", "C-1")).status_code == 202
    auth = {"authorization": "Bearer metrics-token-for-tests"}

    def scrape() -> str:
        e.app.state.measurements.refresh(force=True)
        return e.client.get("/metrics", headers=auth).text

    assert sample(scrape(), "homereach_sli_measured", sli="audit_chain_integrity") == 0  # no pass has run: nothing is claimed
    with e.session() as s:
        res = fullpass.run(s, e.app.state.audit_sink, e.now)
    assert res.bad == 0 and res.seq >= 2
    text = scrape()
    assert sample(text, "homereach_sli_measured", sli="audit_chain_integrity") == 1
    assert sample(text, "homereach_audit_chain_verified_seq") == res.seq and sample(text, "homereach_audit_chain_failures") == 0
    with pg.connect() as c:  # the result lives in the deployment-wide table, not in a tenant table
        keys = {k: v for k, v in c.exec_driver_sql("SELECT key, value FROM system_state").all()}
    assert keys[fullpass.KEY_SEQ] == res.seq and keys[fullpass.KEY_BAD] == 0
    with pg.begin() as c:  # an edit to an old record: the pass finds it, then the scrape reports it
        c.exec_driver_sql("UPDATE audit_event SET actor = 'mallory' WHERE seq = 1")
    with e.session() as s:
        assert fullpass.run(s, e.app.state.audit_sink, e.now).bad == 1
    assert sample(scrape(), "homereach_audit_chain_failures") == 1


def test_legal_hold_has_forced_rls_and_purge_respects_foreign_keys_on_postgres(pg):
    from homereach.retention.purge import RetentionPolicy

    from .test_retention_legal_hold import close_old, purge

    with pg.connect() as c:
        row = c.exec_driver_sql("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname='legal_hold'").one()
    assert tuple(row) == (True, True)
    e = Env(url=PG_URL)
    e.init()
    e.add_ready_referral("S-900")
    assert e.book("S-900", e.first_slot("S-900", "C-1")).status_code == 202
    close_old(e, "S-900")
    policy = RetentionPolicy({"closed_referral": 30})
    assert e.call("POST", "/legal-holds", "priv", json={"scope_kind": "referral", "scope_ref": "S-900",
                                                         "matter_ref": "MATTER-001", "rationale": "hold"}).status_code == 201
    assert purge(e, policy, dry_run=False).blocked["legal_hold"] == 1
    hold_id = e.call("GET", "/legal-holds", "priv").json()["items"][0]["id"]
    assert e.call("POST", f"/legal-holds/{hold_id}/release", "priv", json={"release_ref": "REL-001", "rationale": "done"}).status_code == 200
    assert purge(e, policy, dry_run=False).counts["closed_referral"] == 1  # appointment, verifications, events removed in FK order
    with e.session() as s:
        assert s.get(M.Referral, "S-900") is None


def test_schema_status_and_readyz_on_postgres(pg):
    from alembic.script import ScriptDirectory

    from homereach.persistence.schema_version import schema_status

    scripts = ScriptDirectory(str(BACKEND / "migrations"))
    head = scripts.get_current_head()
    older = scripts.get_revision(head).down_revision

    assert schema_status(pg, BACKEND / "migrations").ok
    e = Env(url=PG_URL)
    r = e.client.get("/readyz")
    assert r.status_code == 200, r.text
    assert r.json()["checks"] == {"database": "ok", "schema": "ok", "recovery_epoch": "ok", "keys": "ok", "model": "skipped"}

    with pg.begin() as c:  # simulate a deploy where the migration step was skipped
        c.exec_driver_sql(f"UPDATE alembic_version SET version_num = '{older}'")
    assert schema_status(pg, BACKEND / "migrations").state == "behind"
    r = e.client.get("/readyz")
    assert r.status_code == 503 and r.json()["checks"]["schema"] == "fail"
    assert older not in r.text and head not in r.text  # revision names stay in the logs, not the response

def test_audit_chain_rotates_keys_on_postgres(pg):
    """Migration 0006 adds `audit_event.key_id`; a chain sealed by two ring keys verifies, and a forged key id is caught."""
    from homereach.persistence.audit_sink import SqlAuditSink
    from homereach.security.keyring import KeyRing

    a, b = b"a" * 32, b"b" * 32
    with Session(pg) as s:
        SqlAuditSink(KeyRing("audit", [("a", a)], "a")).append(
            s, kind="read", actor="u", tenant="t1", action="one", purpose="audit", result="allow", correlation_id="c1")
        both = KeyRing("audit", [("a", a), ("b", b)], "b")
        sink = SqlAuditSink(both)
        sink.append(s, kind="read", actor="u", tenant="t1", action="two", purpose="audit", result="allow", correlation_id="c2")
        s.commit()
        assert sink.verify(s) is None
        assert [r.key_id for r in s.query(M.AuditEventRow).order_by(M.AuditEventRow.seq)] == ["a", "b"]
        s.execute(text("UPDATE audit_event SET key_id = 'a' WHERE seq = 2"))
        s.commit()
        assert sink.verify(s) == 2


def test_sli_measurements_read_through_row_level_security(pg):
    """Tenant tables are empty without a tenant context, so the gauges must read them one tenant at a time. Run as a plain role,
    which RLS applies to (the CI user is a superuser and would bypass it, proving nothing)."""
    import re

    from sqlalchemy import event

    from homereach.persistence.db import session_factory

    _app_role(pg)
    e = Env(url=PG_URL, metrics_token="metrics-token-for-tests")
    e.init()
    with e.session() as s:
        s.add(M.OutboxEvent(id="ob-1", tenant_id="t1", topic="writeback", idempotency_key="k-1", correlation_id="c", status="pending",
                            available_at=e.now - timedelta(minutes=7)))
        s.commit()
    rls = create_engine(PG_URL)

    @event.listens_for(rls, "connect")
    def _plain_role(dbapi, _record):
        cur = dbapi.cursor()
        cur.execute("SET ROLE app_rls")
        cur.close()
        dbapi.commit()

    try:
        with session_factory(rls)() as s:
            assert s.execute(text("SELECT count(*) FROM outbox_event")).scalar() == 0  # no tenant context: every row hidden
        e.app.state.session_factory = session_factory(rls)
        e.app.state.measurements.refresh(force=True)
        body = e.client.get("/metrics", headers={"authorization": "Bearer metrics-token-for-tests"}).text
    finally:
        rls.dispose()
    assert re.search(r"^homereach_queue_oldest_age_seconds 420$", body, re.M)
    assert re.search(r'^homereach_outbox_events\{status="pending"\} [1-9]', body, re.M)
    assert re.search(r'^homereach_sli_measured\{sli="queue_lag"\} 1$', body, re.M)
    assert re.search(r"^homereach_audit_chain_failures 0$", body, re.M)


# ---- audit appends under concurrency (found by the load harness at volume, OPS-10) --------------------------------------
def test_concurrent_audit_appends_do_not_collide_and_leave_a_gapless_verifying_chain(pg):
    """The head used to be read with SELECT ... FOR UPDATE on the head row. In READ COMMITTED a waiter wakes on the same, unchanged
    row, takes the same next sequence number and fails on the primary key, which surfaced as a 409 to a person who only read."""
    from concurrent.futures import ThreadPoolExecutor

    from homereach.persistence.audit_sink import SqlAuditSink
    from homereach.persistence.db import session_factory

    sink = SqlAuditSink(b"test-audit-key")
    factory = session_factory(pg)

    def worker(n: int) -> int:
        done = 0
        for i in range(5):
            with factory() as s:
                sink.append(s, kind="read", actor=f"u{n}", tenant="t1", action="referral.read", purpose="treatment", result="allow",
                            correlation_id=f"c{n}-{i}")
                s.commit()
                done += 1
        return done

    with ThreadPoolExecutor(max_workers=12) as pool:
        assert sum(pool.map(worker, range(12))) == 60  # an exception from any worker would surface here
    with factory() as s:
        seqs = [r[0] for r in s.execute(text("SELECT seq FROM audit_event ORDER BY seq")).all()]
        assert seqs == list(range(1, 61))
        assert sink.verify(s) is None


def test_concurrent_reads_over_http_are_not_refused_as_conflicts(pg):
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor

    e = Env(url=PG_URL)
    e.init()

    def read(i: int) -> int:
        return e.call("GET", f"/referrals/S-10{i % 3 + 1}").status_code

    with ThreadPoolExecutor(max_workers=12) as pool:
        codes = Counter(pool.map(read, range(48)))
    assert codes == {200: 48}, codes
    with e.session() as s:
        assert e.app.state.audit_sink.verify(s) is None


def test_a_writer_that_cannot_get_the_chain_lock_gives_up_quickly_and_the_bound_does_not_linger(pg):
    """Waiting forever holds a pooled connection and a thread; the bound turns a stall into a refusal (503) the system recovers from."""
    import time

    from sqlalchemy.exc import OperationalError

    from homereach.persistence.audit_sink import CHAIN_LOCK_KEY, SqlAuditSink
    from homereach.persistence.db import session_factory

    factory = session_factory(pg)
    seen: list[tuple[float, bool]] = []
    sink = SqlAuditSink(b"test-audit-key", lock_wait_ms=300, on_lock_wait=lambda seconds, timed_out: seen.append((seconds, timed_out)))
    with factory() as holder:
        holder.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": CHAIN_LOCK_KEY})  # another writer is mid-request
        began = time.monotonic()
        with factory() as waiter, pytest.raises(OperationalError) as raised:
            sink.append(waiter, kind="read", actor="u", tenant="t1", action="referral.read", purpose="treatment", result="allow",
                        correlation_id="c1")
        waited = time.monotonic() - began
        assert waited < 3.0
        assert getattr(raised.value.orig, "sqlstate", None) == "55P03"  # the lock wait, not some other database error
        assert len(seen) == 1 and seen[0][1] is True and seen[0][0] >= 0.2
        holder.rollback()
    with factory() as s:
        assert s.execute(text("SELECT count(*) FROM audit_event")).scalar() == 0  # the refused writer left nothing behind
        sink.append(s, kind="read", actor="u", tenant="t1", action="referral.read", purpose="treatment", result="allow", correlation_id="c2")
        assert seen[-1][1] is False and seen[-1][0] < 1.0  # a wait that got the lock is recorded, and not as a timeout
        assert s.execute(text("SHOW lock_timeout")).scalar() == "0"  # reset after the wait: later statements in the request are unbounded as before
        s.commit()
        assert sink.verify(s) is None
