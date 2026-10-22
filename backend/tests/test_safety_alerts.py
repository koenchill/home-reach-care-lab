"""Lone-worker alerts that survive a restart: raised for a visit still checked in past planned end plus grace, shown with the minimum a
responder needs, acknowledged and closed only by a named person, counted by the metrics without anyone having to look."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from homereach.domain.safety import MINIMUM_RESPONDER_DATA
from homereach.persistence import models as M
from homereach.persistence import safety

from .apihelp import NOW, Env
from .test_api import _booked
from .test_metrics import sample

NOTE = "Reached the clinician by phone; battery had died."
GRACE = timedelta(minutes=15)


@pytest.fixture
def env() -> Env:
    e = Env(metrics_token="metrics-token-for-tests")
    e.init()
    return e


def checked_in(env: Env, location: str = "gps-ref-77") -> dict:
    """A booked, confirmed visit that the clinician has checked in to. Returns the appointment id and its planned end."""
    a = _booked(env)
    env.confirm(a["id"])
    r = env.call("POST", f"/visits/{a['id']}/check-ins", "clin1",
                 json={"kind": "check_in", "occurred_at": NOW.isoformat(), "location_ref": location})
    assert r.status_code == 201, r.text
    with env.session() as s:
        row = s.get(M.Appointment, a["id"])
        return {"id": a["id"], "end": row.end, "clinician": row.clinician_id}


def alerts(env: Env, who: str = "oncall") -> list[dict]:
    r = env.call("GET", "/safety/alerts", who)
    assert r.status_code == 200, r.text
    return r.json()["alerts"]


def audit(env: Env, action: str) -> list[M.AuditEventRow]:
    with env.session() as s:
        return list(s.execute(select(M.AuditEventRow).where(M.AuditEventRow.action == action).order_by(M.AuditEventRow.seq)).scalars())


def raised(env: Env) -> dict:
    visit = checked_in(env)
    env.now = visit["end"] + GRACE + timedelta(minutes=1)
    (alert,) = alerts(env)
    return alert


def test_nothing_is_raised_until_planned_end_plus_grace_and_then_exactly_once_with_the_minimum_data(env):
    visit = checked_in(env)
    env.now = visit["end"] + GRACE - timedelta(seconds=1)
    assert alerts(env) == []
    env.now = visit["end"] + GRACE + timedelta(minutes=1)
    (a,) = alerts(env)
    assert a["appointment_id"] == visit["id"] and a["clinician_id"] == visit["clinician"]
    assert a["state"] == "open" and a["level"] == "primary" and a["respond_now"] == "on_call_supervisor"
    assert a["last_known_location_ref"] == "gps-ref-77"
    assert a["raised_at"] == (visit["end"] + GRACE).isoformat() and a["minutes_open"] == 1
    assert set(MINIMUM_RESPONDER_DATA) <= set(a) | {"planned_end"}
    assert not {"patient_ref", "name", "address", "phone"} & set(a)
    assert alerts(env)[0]["id"] == a["id"] and len(alerts(env)) == 1  # looking again does not raise another
    assert len(audit(env, "safety.alert.raised")) == 1


def test_it_shows_who_should_be_responding_as_time_passes_and_an_acknowledgement_stops_the_escalation(env):
    a = raised(env)
    with env.session() as s:
        base = s.get(M.SafetyAlertRow, a["id"]).raised_at
    expect = [(5, "primary", "on_call_supervisor"), (12, "backup", "operations_leader"), (25, "welfare_check", "welfare_check_protocol_v1")]
    for minutes, level, who in expect:
        env.now = base + timedelta(minutes=minutes)
        (now_view,) = alerts(env)
        assert (now_view["level"], now_view["respond_now"]) == (level, who), minutes
    r = env.call("POST", f"/safety/alerts/{a['id']}/acknowledge", "oncall")
    assert r.status_code == 200 and r.json()["state"] == "acknowledged" and r.json()["acknowledged_by"] == "oncall-1"
    env.now = base + timedelta(hours=2)
    assert alerts(env)[0]["level"] == "acknowledged"
    again = env.call("POST", f"/safety/alerts/{a['id']}/acknowledge", "ops")
    assert again.status_code == 409 and "oncall-1" in again.text  # the first acknowledgement stands
    assert [r.actor for r in audit(env, "safety.alert.acknowledge")] == ["oncall-1"]


def test_the_backup_responder_can_acknowledge_and_nobody_else_can_read_or_act(env):
    a = raised(env)
    for who in ("coord", "sched", "clin1", "priv", "tadmin", "admin", "audit", "rev"):
        assert env.call("GET", "/safety/alerts", who).status_code == 403, who
        assert env.call("POST", f"/safety/alerts/{a['id']}/acknowledge", who).status_code == 403, who
        assert env.call("POST", f"/safety/alerts/{a['id']}/close", who, json={"outcome": "safe"}).status_code == 403, who
    assert env.client.get("/api/v1/safety/alerts").status_code == 401
    assert env.call("POST", f"/safety/alerts/{a['id']}/acknowledge", "ops").status_code == 200  # operations leader is the backup


def test_closing_records_a_fixed_outcome_by_a_named_person_and_cannot_be_changed(env):
    a = raised(env)
    assert env.call("POST", f"/safety/alerts/{a['id']}/close", "oncall", json={"outcome": "fine"}).status_code == 422
    assert env.call("POST", f"/safety/alerts/{a['id']}/close", "oncall", json={}).status_code == 422
    assert env.call("POST", f"/safety/alerts/{a['id']}/close", "oncall", json={"outcome": "safe", "comment": "x" * 301}).status_code == 422
    r = env.call("POST", f"/safety/alerts/{a['id']}/close", "oncall", json={"outcome": "safe", "comment": NOTE})
    body = r.json()
    assert r.status_code == 200 and body["state"] == "closed" and body["disposition"] == "safe"
    assert body["disposition_by"] == "oncall-1" and body["acknowledged_by"] == "oncall-1" and body["disposition_note"] == NOTE
    assert env.call("POST", f"/safety/alerts/{a['id']}/close", "ops", json={"outcome": "emergency_called"}).status_code == 409
    assert env.call("POST", f"/safety/alerts/{a['id']}/acknowledge", "ops").status_code == 409
    assert alerts(env)[0]["disposition"] == "safe"  # still listed for a week, with its outcome
    closes = audit(env, "safety.alert.close")
    assert len(closes) == 1 and closes[0].details["outcome"] == "safe"
    assert NOTE not in str([r.details for r in audit(env, "safety.alert.close") + audit(env, "safety.alert.raised")])  # free text stays off the chain
    with env.session() as s:
        assert env.app.state.audit_sink.verify(s) is None


def test_a_late_check_out_does_not_close_the_alert(env):
    visit = checked_in(env)
    env.now = visit["end"] + GRACE + timedelta(minutes=1)
    (a,) = alerts(env)
    out = env.call("POST", f"/visits/{visit['id']}/check-ins", "clin1", json={"kind": "check_out", "occurred_at": env.now.isoformat()})
    assert out.status_code == 201
    (still,) = alerts(env)
    assert still["id"] == a["id"] and still["state"] == "open"  # only a person recording an outcome closes it


def test_closed_alerts_leave_the_list_after_a_week_and_unknown_or_malformed_ids_are_refused(env):
    a = raised(env)
    assert env.call("POST", f"/safety/alerts/{a['id']}/close", "oncall", json={"outcome": "unreachable_escalated"}).status_code == 200
    env.now += timedelta(days=8)
    assert alerts(env) == []
    assert env.call("POST", "/safety/alerts/sa-000000000000/acknowledge", "oncall").status_code == 404
    assert env.call("POST", "/safety/alerts/not-an-id/acknowledge", "oncall").status_code == 422


def test_an_alert_is_scoped_to_its_tenant(env):
    a = raised(env)
    with env.session() as s:
        row = s.get(M.SafetyAlertRow, a["id"])
        with pytest.raises(Exception, match="not found"):
            safety.get_alert(s, "t2", row.id)


# ---- the metric ----------------------------------------------------------------------------------------------------------------
def scrape_at(env: Env, at) -> str:
    env.now = at
    clock = getattr(env, "_t", 0.0) + 1000.0  # past the 30 s cache every time
    env._t = clock
    env.app.state.measurements._mono = lambda: clock
    r = env.client.get("/metrics", headers={"authorization": "Bearer metrics-token-for-tests"})
    assert r.status_code == 200, r.text
    return r.text


def test_overdue_is_counted_from_the_visit_itself_so_nobody_has_to_look_and_clears_on_acknowledgement(env):
    visit = checked_in(env)
    primary = safety.POLICY.primary_ack
    text = scrape_at(env, visit["end"] + GRACE + primary - timedelta(seconds=1))
    assert sample(text, "homereach_safety_alerts_overdue") == 0 and sample(text, "homereach_sli_measured", sli="missed_checkout_alerts") == 1
    text = scrape_at(env, visit["end"] + GRACE + primary + timedelta(seconds=1))
    assert sample(text, "homereach_safety_alerts_overdue") == 1  # no alert row exists yet; the visit is counted anyway
    with env.session() as s:
        assert s.scalar(select(M.SafetyAlertRow.id)) is None
    (a,) = alerts(env)
    assert sample(scrape_at(env, env.now), "homereach_safety_alerts_overdue") == 1  # recorded now: counted once, not twice
    env.call("POST", f"/safety/alerts/{a['id']}/acknowledge", "oncall")
    assert sample(scrape_at(env, env.now), "homereach_safety_alerts_overdue") == 0
    assert sample(scrape_at(env, env.now), "homereach_safety_alerts_raised_total") == 1


def test_a_visit_that_checked_out_in_time_is_never_counted(env):
    visit = checked_in(env)
    env.call("POST", f"/visits/{visit['id']}/check-ins", "clin1", json={"kind": "check_out", "occurred_at": NOW.isoformat()})
    text = scrape_at(env, visit["end"] + timedelta(hours=3))
    assert sample(text, "homereach_safety_alerts_overdue") == 0
