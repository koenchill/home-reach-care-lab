"""The field clinician's cached schedule (INT-7): own visits only, fewest fields, only what can still be acted on offline."""

from __future__ import annotations

from datetime import timedelta

import pytest

from homereach.api.routes import SCHEDULE_FIELDS
from homereach.persistence import models as M

from .apihelp import Env
from .test_api import _booked


@pytest.fixture
def env() -> Env:
    e = Env()
    e.init()
    return e


def visit_start(env: Env, appointment_id: str):
    with env.session() as s:
        return s.get(M.Appointment, appointment_id).start


def schedule(env: Env, who: str = "clin1", **params):
    q = "&".join(f"{k}={v}" for k, v in params.items())
    return env.call("GET", "/offline/schedule" + (f"?{q}" if q else ""), who)


def test_it_lists_only_the_callers_confirmed_visits_with_the_minimum_fields(env: Env):
    a = _booked(env)  # reservation pending: not confirmed yet, so not actionable offline
    assert schedule(env).json()["visits"] == []
    env.confirm(a["id"])
    env.now = visit_start(env, a["id"]) - timedelta(hours=2)  # the shift is about to begin
    body = schedule(env).json()
    assert [v["appointment_id"] for v in body["visits"]] == [a["id"]]
    visit = body["visits"][0]
    assert set(visit) == set(SCHEDULE_FIELDS) and body["fields"] == list(SCHEDULE_FIELDS)
    assert visit["state"] == "source_confirmed" and visit["assignment_version"] == 1 and visit["referral_id"] == "S-101"
    assert not {"patient_ref", "name", "address", "phone", "notes"} & set(visit)
    assert schedule(env, "clin2").json()["visits"] == []  # another clinician sees nothing of it


def test_the_window_covers_the_shift_and_a_checked_in_visit_stays(env: Env):
    a = _booked(env)
    env.confirm(a["id"])
    with env.session() as s:
        row = s.get(M.Appointment, a["id"])
        start = row.start
        s.commit()
    env.now = start - timedelta(hours=30)
    assert schedule(env, hours=24).json()["visits"] == []  # too far ahead
    env.now = start - timedelta(hours=2)
    assert len(schedule(env).json()["visits"]) == 1
    env.now = start + timedelta(hours=8)
    assert schedule(env).json()["visits"] == []  # long past
    with env.session() as s:
        s.get(M.Appointment, a["id"]).state = "checked_in"
        s.commit()
    env.now = start + timedelta(hours=1)
    assert [v["state"] for v in schedule(env).json()["visits"]] == ["checked_in"]


def test_only_field_clinicians_may_read_it_and_the_window_is_bounded(env: Env):
    for who in ("coord", "rev", "admin"):
        assert schedule(env, who).status_code == 403
    assert env.client.get("/api/v1/offline/schedule").status_code == 401
    assert schedule(env, hours=0).status_code == 422 and schedule(env, hours=25).status_code == 422