"""PostgreSQL-only: two people changing the same record at once, a worker racing a person, and a denied first request.

SQLite cannot show any of these. An in-memory database shares one connection, and a file database takes its write lock at BEGIN, so
two requests never overlap. Skipped unless HOMEREACH_TEST_PG_URL is set (CI provides a postgres service)."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select, text

from homereach.integration.fakes import FakeScheduler
from homereach.integration.jobs import run_writebacks
from homereach.persistence import models as M
from homereach.persistence.audit_sink import CHAIN_LOCK_KEY

from .apihelp import Env
from .test_integration import claim, jc
from .test_postgres import PG_URL, pg  # noqa: F401  (the fixture)

pytestmark = pytest.mark.skipif(not PG_URL, reason="HOMEREACH_TEST_PG_URL not set")


def _env() -> Env:
    e = Env(url=PG_URL)
    e.init()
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
            return answer

    rep = run_writebacks(jc(e), claim("job.writeback_schedule"), SlowScheduler())
    assert rep.confirmed == 0
    with e.session() as s:
        assert s.get(M.Appointment, a["id"]).state == "cancelled_patient"  # the person's decision was not overwritten
        assert s.get(M.Referral, "S-101").state == "ready"
