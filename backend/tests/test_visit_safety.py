"""A clinician who checked in is followed until they check out, whatever happens to the booking; and nothing they record is lost."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from homereach.integration.fakes import FakeScheduler
from homereach.integration.jobs import run_reconcile
from homereach.persistence import models as M
from homereach.persistence import services as svc

from .apihelp import NOW, Env
from .test_api import _booked, _confirm_for_real, _ev, _lease
from .test_integration import claim, jc
from .test_metrics import sample
from .test_safety_alerts import GRACE, alerts, checked_in, scrape_at


@pytest.fixture
def env() -> Env:
    e = Env(metrics_token="metrics-token-for-tests")
    e.init()
    return e


def dispute(env: Env, appointment_id: str) -> None:
    with env.session() as s:
        assert svc.raise_appointment_exception(s, s.get(M.Appointment, appointment_id), {"source": "changed"}, {"local": "checked in"},
                                               "worker", env.now, "the source changed the referral", "corr-test")
        s.commit()


def visit(env: Env, appointment_id: str) -> M.Appointment:
    with env.session() as s:
        return s.get(M.Appointment, appointment_id)


def check_out(env: Env, appointment_id: str):
    return env.call("POST", f"/visits/{appointment_id}/check-ins", "clin1", json={"kind": "check_out", "occurred_at": env.now.isoformat()})


def sync(env: Env, lease: dict, *events: dict, who: str = "clin1"):
    r = env.call("POST", "/offline-sync", who, json={"lease_token": lease["lease_token"], "device_id": "device-001", "events": list(events)})
    assert r.status_code == 200, r.text
    return r.json()["results"]


# ---- the alert follows the clinician, not the booking -----------------------------------------------------------------------------
def test_a_disputed_visit_still_raises_the_missed_check_out_alert(env: Env):
    v = checked_in(env)
    dispute(env, v["id"])
    text = scrape_at(env, v["end"] + GRACE + timedelta(minutes=11))
    assert sample(text, "homereach_safety_alerts_overdue") == 1
    (a,) = alerts(env)
    assert a["appointment_id"] == v["id"] and a["last_known_location_ref"] == "gps-ref-77"


def test_cancelling_the_dispute_does_not_hide_a_clinician_who_never_left(env: Env):
    v = checked_in(env)
    dispute(env, v["id"])
    r = env.call("POST", f"/appointments/{v['id']}/resolve", "recon", json={
        "resolution": "cancel", "resolution_ref": "phone-17", "rationale": "the source has no booking",
        "expected_version": visit(env, v["id"]).version})
    assert r.status_code == 200 and r.json()["appointment"]["state"] == "cancelled_operational"
    env.now = v["end"] + GRACE + timedelta(minutes=1)
    assert [a["appointment_id"] for a in alerts(env)] == [v["id"]]


def test_a_clinician_can_check_out_of_a_disputed_visit_once_and_the_dispute_stays_open(env: Env):
    v = checked_in(env)
    dispute(env, v["id"])
    raised_at = visit(env, v["id"]).updated_at
    env.now = NOW + timedelta(hours=1)
    ok = check_out(env, v["id"])
    assert ok.status_code == 201 and ok.json()["state"] == "unresolved"
    row = visit(env, v["id"])
    assert row.clinician_on_site is False and row.updated_at == raised_at  # the owner's time to resolve it is not restarted
    assert check_out(env, v["id"]).status_code == 409
    env.now = v["end"] + GRACE + timedelta(hours=1)
    assert alerts(env) == []


def test_a_disputed_visit_that_never_started_cannot_be_checked_out(env: Env):
    a = _booked(env)
    env.confirm(a["id"])
    dispute(env, a["id"])
    assert check_out(env, a["id"]).status_code == 409


@pytest.mark.parametrize("left,expected", [(False, "checked_in"), (True, "documentation_pending")])
def test_confirming_a_dispute_returns_the_visit_to_where_it_was(env: Env, left: bool, expected: str):
    a = _booked(env)
    scheduler = FakeScheduler()
    scheduler.writeback(f"book:{a['id']}:1", {"appointment_id": a["id"]})
    _confirm_for_real(env, a["id"])
    env.call("POST", f"/visits/{a['id']}/check-ins", "clin1", json={"kind": "check_in", "occurred_at": NOW.isoformat()})
    dispute(env, a["id"])
    if left:
        assert check_out(env, a["id"]).status_code == 201
    assert run_reconcile(jc(env), claim("job.reconcile"), scheduler)["remote_found"] == 1
    r = env.call("POST", f"/appointments/{a['id']}/resolve", "recon", json={
        "resolution": "confirm", "resolution_ref": "audit-9", "rationale": "the source holds it",
        "expected_version": visit(env, a["id"]).version})
    assert r.status_code == 200 and r.json()["appointment"]["state"] == expected  # it used to go back to source_confirmed


# ---- the device ------------------------------------------------------------------------------------------------------------------
def test_the_device_still_lists_a_disputed_visit_and_can_check_out_of_it(env: Env):
    v = checked_in(env)
    lease = _lease(env)
    dispute(env, v["id"])
    env.now = NOW + timedelta(hours=1)
    listed = env.call("GET", "/offline/schedule?hours=24", "clin1").json()["visits"]
    assert [(x["appointment_id"], x["state"]) for x in listed] == [(v["id"], "unresolved")]
    (r,) = sync(env, lease, _ev(v["id"], "check_out", 50))
    assert r["applied"] is True and visit(env, v["id"]).clinician_on_site is False
    assert env.call("GET", "/offline/schedule?hours=24", "clin1").json()["visits"] == []


def test_a_note_is_stored_and_readable_by_the_care_team_and_stays_out_of_the_history_and_the_chain(env: Env):
    v = checked_in(env)
    lease = _lease(env)
    env.now = NOW + timedelta(hours=1)
    text = "Gate code changed; dog in the yard."
    (r,) = sync(env, lease, _ev(v["id"], "visit_note", 20, payload={"text": text}))
    assert r["status"] == "accepted_unverified" and r["applied"] is True
    for who in ("clin1", "coord", "rev"):
        got = env.call("GET", f"/visits/{v['id']}/notes", who)
        assert got.status_code == 200 and [(n["text"], n["by"]) for n in got.json()["items"]] == [(text, "clin-1")], who
        assert got.json()["items"][0]["occurred_at"] == (NOW + timedelta(minutes=20)).isoformat()
    for who in ("ops", "sci", "audit"):
        assert env.call("GET", f"/visits/{v['id']}/notes", who).status_code == 403, who
    with env.session() as s:
        elsewhere = [str(x.evidence) + x.rationale for x in s.execute(select(M.StateEventRow)).scalars()]
        elsewhere += [str(x.details) for x in s.execute(select(M.AuditEventRow)).scalars()]
        elsewhere += [str(x.payload) for x in s.execute(select(M.ChangeFeed)).scalars()]
    assert not any("Gate code" in x for x in elsewhere)


def test_sending_the_same_events_again_changes_nothing_and_is_answered_as_accepted(env: Env):
    a = _booked(env)
    env.confirm(a["id"])
    lease = _lease(env)
    env.now = NOW + timedelta(hours=1)
    events = [_ev(a["id"], "check_in", 5), _ev(a["id"], "visit_note", 10, payload={"text": "all well"}), _ev(a["id"], "check_out", 40)]
    assert all(r["applied"] for r in sync(env, lease, *events))
    version = visit(env, a["id"]).version
    again = sync(env, lease, *events)  # the first reply was lost on the way back
    assert [(r["status"], r["applied"]) for r in again] == [("accepted", True)] * 3
    assert visit(env, a["id"]).version == version
    assert len(env.call("GET", f"/visits/{a['id']}/notes").json()["items"]) == 1


def test_an_event_id_counts_once_in_a_batch_and_cannot_be_reused_for_something_else(env: Env):
    a = _booked(env)
    env.confirm(a["id"])
    lease = _lease(env)
    env.now = NOW + timedelta(hours=1)
    first = _ev(a["id"], "check_in", 5, "evt-same-0001")
    results = sync(env, lease, first, first)
    assert [(r["status"], r["applied"]) for r in results] == [("accepted_unverified", True)] * 2
    (r,) = sync(env, lease, _ev(a["id"], "visit_note", 6, "evt-same-0001", payload={"text": "different"}))
    assert (r["status"], r["code"], r["applied"]) == ("conflict", "idempotency_key_reuse", False)
    (r,) = sync(env, lease, _ev(a["id"], "visit_note", 7, payload={"text": "   "}))
    assert r["status"] == "rejected"
