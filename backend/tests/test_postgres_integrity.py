"""PostgreSQL-only: two people changing the same record at once, a worker racing a person, and a denied first request.

SQLite cannot show any of these. An in-memory database shares one connection, and a file database takes its write lock at BEGIN, so
two requests never overlap. Skipped unless HOMEREACH_TEST_PG_URL is set (CI provides a postgres service)."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event, func, select, text

from homereach.integration.fakes import FakeScheduler
from homereach.integration.jobs import run_writebacks
from homereach.persistence import models as M
from homereach.persistence.audit_sink import CHAIN_LOCK_KEY

from .apihelp import NOW, Env
from .test_integration import claim, jc
from .test_postgres import BACKEND, PG_URL, _app_role, pg  # noqa: F401  (the fixture)

pytestmark = pytest.mark.skipif(not PG_URL, reason="HOMEREACH_TEST_PG_URL not set")


def _env() -> Env:
    e = Env(url=PG_URL)
    e.init()
    return e


def _plain_role_env(engine) -> Env:
    """The service connected as a role that row-level security applies to. The test's own sessions name the tenant, as the jobs do."""
    _app_role(engine)
    e = Env(url=f"{PG_URL}?options=-c%20role%3Dapp_rls")
    factory = e.app.state.session_factory

    def session():
        s = factory()
        event.listen(s, "after_begin", lambda _s, _t, conn: conn.execute(text("SELECT set_config('app.tenant_id', 't1', true)")))
        return s

    e.session = session
    e.init()
    with factory() as s:
        assert s.execute(select(func.count()).select_from(M.Referral)).scalar() == 0  # hidden without a tenant, so the policy applies
    return e


def _overlap(engine, *calls):
    """Run the calls so that every one has loaded its rows before any of them can write.

    Each request waits for the audit chain's lock after it has read the record and before it changes it. Holding that lock until
    all of them are waiting is the overlap that two people pressing the button together would hit by chance."""
    with engine.connect() as holder, engine.connect() as watcher:
        holder.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": CHAIN_LOCK_KEY})
        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            futures = [pool.submit(c) for c in calls]
            deadline = time.monotonic() + 2.5  # inside the 3 s a request waits for the lock
            while time.monotonic() < deadline:
                waiting = watcher.execute(text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")).scalar()
                watcher.rollback()
                if waiting == len(calls):
                    break
                time.sleep(0.02)
            else:
                holder.rollback()
                raise AssertionError("the requests never overlapped")
            holder.rollback()
            return [f.result() for f in futures]


def _history(e: Env, entity_id: str) -> list[M.StateEventRow]:
    with e.session() as s:
        return list(s.execute(select(M.StateEventRow).where(M.StateEventRow.entity_id == entity_id)
                              .order_by(M.StateEventRow.seq)).scalars())


def test_a_denied_first_request_is_refused_at_once_and_the_denial_is_recorded(pg):  # noqa: F811
    e = _env()
    began = time.monotonic()
    r = e.call("GET", "/workspace", "clin1")  # never seen before, and this role may not read the workspace
    waited = time.monotonic() - began
    assert r.status_code == 403, r.text  # it used to wait for its own lock and answer 503
    assert waited < 2.0
    with e.session() as s:
        rows = s.execute(select(M.AuditEventRow).where(M.AuditEventRow.actor == "clin-1").order_by(M.AuditEventRow.seq)).scalars().all()
        assert [(x.action, x.result.split(":")[0]) for x in rows] == [("access.subject_first_seen", "allow"), ("workspace.read", "deny")]
        assert s.get(M.AccessSubject, ("t1", "clin-1")) is not None  # who asked is kept, although nothing was allowed
        assert e.app.state.audit_sink.verify(s) is None


def test_two_changes_to_one_referral_at_once_leave_exactly_one(pg):  # noqa: F811
    e = _env()
    version = e.call("GET", "/referrals/S-101", "coord").json()["version"]
    e.call("GET", "/referrals/S-101", "sched")  # both people are already known, so neither writes a first-seen record below
    hold = {"hold_reason": "awaiting callback", "rationale": "family asked to wait", "expected_version": version}
    close = {"closure_reason": "patient declined", "rationale": "declined by phone", "expected_version": version}
    held, closed = _overlap(
        pg,
        lambda: e.call("POST", "/referrals/S-101/holds", "coord", json=hold),
        lambda: e.call("POST", "/referrals/S-101/close", "sched", json=close))
    codes = sorted([held.status_code, closed.status_code])
    assert codes in ([200, 409], [201, 409]), (held.text, closed.text)
    loser = held if held.status_code == 409 else closed
    assert loser.json()["error"]["code"] == "version_conflict"
    after = e.call("GET", "/referrals/S-101").json()
    assert after["version"] == version + 1
    assert after["state"] == ("on_hold" if held.status_code == 201 else "closed")
    assert [h.to_state for h in _history(e, "S-101")] == [after["state"]]


def test_two_cancellations_of_one_appointment_at_once_leave_exactly_one(pg):  # noqa: F811
    e = _env()
    a = e.book("S-101", e.first_slot("S-101", "C-1")).json()["appointment"]
    e.call("GET", "/referrals/S-101", "sched")

    def cancel(who: str, category: str):
        return e.call("POST", f"/appointments/{a['id']}/cancel", who, json={
            "category": category, "rationale": "asked for by phone", "expected_version": a["version"]},
            headers={"idempotency-key": f"race-cancel-{who}"})

    first, second = _overlap(pg, lambda: cancel("coord", "patient"), lambda: cancel("sched", "operational"))
    assert sorted([first.status_code, second.status_code]) == [200, 409], (first.text, second.text)
    assert len([h for h in _history(e, a["id"]) if h.command.startswith("cancel_")]) == 1


def test_the_migrations_mark_existing_visits_when_run_by_an_ordinary_owner(pg, monkeypatch):  # noqa: F811
    """A deployment does not migrate as a superuser, and forced row-level security hides every row from an ordinary table owner."""
    e = _env()
    with e.session() as s:
        base = {"tenant_id": "t1", "referral_id": "S-101", "clinician_id": "C-1", "referral_version_at_booking": 1}
        states = {"A-in": "unresolved", "A-out": "unresolved", "A-never": "unresolved", "A-old": "cancelled_patient"}
        for i, (aid, state) in enumerate(states.items()):
            at = NOW + timedelta(days=30 + i)
            s.add(M.Appointment(id=aid, state=state, start=at, end=at + timedelta(hours=1), **base))
        for aid, state, days in (("A-held", "cancelled_patient", 3), ("A-moved", "rescheduled", 3), ("A-past", "cancelled_patient", -3)):
            at = datetime.now(UTC) + timedelta(days=days)  # the migration compares with the database's clock
            s.add(M.Appointment(id=aid, state=state, start=at, end=at + timedelta(hours=1), external_id="EXT-1", source_version=1, **base))
        for aid, commands in {"A-in": ["check_in"], "A-out": ["check_in", "check_out"], "A-old": ["check_in"]}.items():
            for seq, name in enumerate(commands, 1):
                s.add(M.StateEventRow(tenant_id="t1", machine="appointment", entity_id=aid, seq=seq, to_state="x", command=name,
                                      actor="clin-1", at=NOW, rationale="r", evidence={}, correlation_id="c"))
        s.commit()
    e.app.state.engine.dispose()
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    command.downgrade(cfg, "0016")
    with pg.begin() as c:
        c.exec_driver_sql("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='migrator') "
                          "THEN CREATE ROLE migrator NOLOGIN; END IF; END $$")
        c.exec_driver_sql("GRANT ALL ON SCHEMA public TO migrator")
        for table in c.exec_driver_sql("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").scalars().all():
            c.exec_driver_sql(f'ALTER TABLE "{table}" OWNER TO migrator')
    monkeypatch.setenv("HOMEREACH_DATABASE_URL", f"{PG_URL}?options=-c%20role%3Dmigrator")
    command.upgrade(cfg, "head")
    with pg.connect() as c:
        on_site = set(c.exec_driver_sql("SELECT id FROM appointment WHERE clinician_on_site").scalars())
        held = set(c.exec_driver_sql("SELECT id FROM appointment WHERE awaiting_source_release").scalars())
        forced = c.exec_driver_sql("SELECT relname FROM pg_class WHERE relforcerowsecurity AND relrowsecurity "
                                   "AND relname IN ('appointment', 'state_event', 'offline_event')").all()
    assert on_site == {"A-in"}
    assert held == {"A-held", "A-moved"}  # the source had confirmed them, and nothing ever told it they were off
    assert len(forced) == 3  # put back, and set on the new table


def test_a_visit_cancelled_while_the_scheduler_is_answering_stays_cancelled(pg):  # noqa: F811
    e = _env()
    a = e.book("S-101", e.first_slot("S-101", "C-1")).json()["appointment"]

    class SlowScheduler(FakeScheduler):
        def writeback(self, idempotency_key, appointment):
            answer = super().writeback(idempotency_key, appointment)  # the source has booked it; its answer is on the way back
            r = e.call("POST", f"/appointments/{a['id']}/cancel", json={
                "category": "patient", "rationale": "patient called", "expected_version": a["version"]},
                headers={"idempotency-key": "cancel-in-flight-1"})
            assert r.status_code == 200, r.text
            second = FakeScheduler()  # another worker runs meanwhile; asking to cancel now would be too early to find the booking
            other = run_writebacks(jc(e), claim("job.writeback_schedule"), second)
            assert (other.released, other.confirmed) == (0, 0) and second.cancel_calls == [] and second.calls == []
            return answer

    scheduler = SlowScheduler()
    rep = run_writebacks(jc(e), claim("job.writeback_schedule"), scheduler)
    assert rep.confirmed == 0 and len(scheduler.remote) == 1
    with e.session() as s:
        appt = s.get(M.Appointment, a["id"])
        assert appt.state == "cancelled_patient" and appt.awaiting_source_release  # the person's decision was not overwritten
        assert s.get(M.Referral, "S-101").state == "ready"
    assert run_writebacks(jc(e), claim("job.writeback_schedule"), scheduler).released == 1
    assert scheduler.remote == {}  # the booking the source made while the visit was being cancelled is gone there too


def test_disclosures_holds_and_the_purge_work_for_a_role_that_row_level_security_applies_to(pg):  # noqa: F811
    """The CI user is a superuser, which skips row-level security, so the whole path runs as a plain role."""
    from . import test_disclosures_and_holds as D

    e = _plain_role_env(pg)
    held, other = D._with_everything(e, "S-900"), D._with_everything(e, "S-901")
    assert sorted(i["disclosed_to"] for i in D.log_of(e, "pt-S-900")["items"]) == ["notice delivery service", "source scheduler"]
    assert D.hold(e, "patient", "pt-S-900").status_code == 201
    D.close_old(e, "S-900")
    D.close_old(e, "S-901")
    rep = D.purge(e, D.ALL, dry_run=False, now=NOW + timedelta(days=400))
    assert rep.counts["closed_referral"] == 1 and rep.blocked["legal_hold"] == 4  # the referral, two events and one receipt
    kept = D._left(e, {held})
    assert kept["outbox_event"] == 2 and kept["idempotency_receipt"] == 1 and kept["appointment"] == 1
    assert D._left(e, {other, "S-901"}) == {"access_disclosure_log": 2}


def test_a_hold_follows_a_linked_patient_for_a_role_that_row_level_security_applies_to(pg):  # noqa: F811
    from . import test_disclosures_and_holds as D

    e = _plain_role_env(pg)
    D.test_a_legal_hold_and_the_disclosure_log_follow_a_linked_patient(e)
