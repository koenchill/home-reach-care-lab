"""Cancel and rebook: the source is told, the time stays taken until it lets go, and the referral can be booked again."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from homereach.integration.fakes import FakeNotifier, FakeScheduler
from homereach.integration.jobs import expire_leases, run_notices, run_reconcile, run_writebacks
from homereach.persistence import models as M

from .apihelp import NOW, Env
from .test_integration import claim, jc

DAY = timedelta(days=1)


@pytest.fixture()
def env() -> Env:
    e = Env()
    e.init()
    return e


def work(env: Env, sched: FakeScheduler, after: timedelta = timedelta(0)):
    return run_writebacks(jc(env, NOW + after), claim("job.writeback_schedule", ttl=DAY), sched)


def reconcile(env: Env, sched: FakeScheduler, after: timedelta = timedelta(0)) -> dict:
    return run_reconcile(jc(env, NOW + after), claim("job.reconcile", ttl=DAY), sched)


def notices(env: Env) -> dict:
    return run_notices(jc(env), claim("job.send_notice", ttl=DAY), FakeNotifier())


def confirmed(env: Env, sched: FakeScheduler) -> tuple[dict, dict]:
    slot = env.first_slot("S-101", "C-1")
    a = env.book("S-101", slot).json()["appointment"]
    assert work(env, sched).confirmed == 1
    return slot, env.call("GET", f"/appointments/{a['id']}").json()


def cancel(env: Env, a: dict, key: str = "cancel-rebook-1") -> dict:
    r = env.call("POST", f"/appointments/{a['id']}/cancel", json={
        "category": "patient", "rationale": "patient called", "expected_version": a["version"]}, headers={"idempotency-key": key})
    assert r.status_code == 200, r.text
    return r.json()


def view(env: Env, a: dict) -> dict:
    return env.call("GET", f"/appointments/{a['id']}").json()


def test_a_cancelled_visit_is_cancelled_at_the_source_before_its_time_is_free(env):
    sched = FakeScheduler()
    slot, a = confirmed(env, sched)
    out = cancel(env, a)
    assert out["appointment"]["awaiting_source_release"] is True and "held until the source" in out["appointment"]["display_state"]
    assert out["referral_reopened"] is True
    env.add_ready_referral("S-300")
    assert env.book("S-300", slot, key="other-patient-1").status_code == 409  # the source still has the first booking
    assert work(env, sched).released == 1
    assert sched.remote == {}
    after = view(env, a)
    assert after["awaiting_source_release"] is False and after["state"] == "cancelled_patient"
    assert env.book("S-300", slot, key="other-patient-2").status_code == 202
    assert work(env, sched).released == 0 and len(sched.cancel_calls) == 1  # told once


def test_a_visit_cancelled_before_the_source_heard_of_it_is_never_booked_there(env):
    sched = FakeScheduler()
    slot = env.first_slot("S-101", "C-1")
    cancel(env, env.book("S-101", slot).json()["appointment"])
    rep = work(env, sched)
    assert (rep.released, rep.confirmed, rep.skipped) == (1, 0, 1)
    assert sched.calls == [] and sched.remote == {}
    assert env.book("S-101", slot).status_code == 202


def test_a_source_that_does_not_answer_is_asked_again_and_the_time_stays_held(env):
    sched = FakeScheduler()
    slot, a = confirmed(env, sched)
    cancel(env, a)
    sched.cancel_outcomes += ["unavailable", "timeout_but_applied"]
    assert work(env, sched).retried == 1
    assert work(env, sched).retried == 0  # not before the backoff has passed
    assert reconcile(env, sched)["released"] == 0  # the cancellation is still being tried; nothing is decided here meanwhile
    assert work(env, sched, timedelta(minutes=5)).retried == 1
    assert view(env, a)["awaiting_source_release"] is True
    assert work(env, sched, timedelta(minutes=30)).released == 1  # the source answers that it has no such booking
    assert view(env, a)["awaiting_source_release"] is False


def test_a_refused_cancellation_needs_a_person_and_is_released_once_the_source_drops_it(env):
    sched = FakeScheduler()
    slot, a = confirmed(env, sched)
    cancel(env, a)
    sched.cancel_outcomes.append("rejected")
    assert work(env, sched).escalated == 1
    env.add_ready_referral("S-300")
    assert env.book("S-300", slot, key="other-patient-1").status_code == 409
    assert reconcile(env, sched)["remote_found"] == 1 and reconcile(env, sched)["unchanged"] == 1
    report = env.call("GET", "/reconciliation/report", "recon").json()
    assert report["dead_letter_count"] == 1
    assert report["awaiting_source_release"] == [{
        "appointment_id": a["id"], "start": a["start"], "state": "cancelled_patient", "needs_person": True, "latest_finding": "remote_found"}]
    sched.remote.clear()  # someone cancelled it in the source system
    assert reconcile(env, sched)["released"] == 1
    report = env.call("GET", "/reconciliation/report", "recon").json()
    assert report["awaiting_source_release"] == [] and report["dead_letter_count"] == 0
    assert env.book("S-300", slot, key="other-patient-2").status_code == 202


def _reschedule(env: Env, a: dict, slot: dict):
    version = env.call("GET", "/referrals/S-101").json()["version"]
    r = env.call("POST", f"/appointments/{a['id']}/reschedule", json={
        "clinician_id": slot["clinician_id"], "start": slot["start"], "rationale": "patient asked for another time",
        "expected_version": a["version"], "expected_referral_version": version}, headers={"idempotency-key": "reschedule-0001"})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_moved_visit_leaves_one_booking_at_the_source_even_when_the_times_overlap(env):
    sched = FakeScheduler()
    slots = [s for s in env.call("GET", "/referrals/S-101/slots").json()["slots"] if s["clinician_id"] == "C-1"]
    a = env.book("S-101", slots[0]).json()["appointment"]
    work(env, sched)
    out = _reschedule(env, view(env, a), slots[1])
    assert out["appointment"]["awaiting_source_release"] is True
    rep = work(env, sched)
    assert (rep.released, rep.confirmed) == (1, 1)
    assert list(sched.remote) == [f"book:{out['replacement']['id']}:1"]
    assert env.call("GET", "/referrals/S-101").json()["state"] == "scheduled"


def test_when_the_source_refuses_the_new_time_the_referral_reopens_and_the_patient_is_told(env):
    sched = FakeScheduler()
    _, a = confirmed(env, sched)
    assert notices(env)["delivered"] == 1  # the confirmation
    other = next(s for s in env.call("GET", "/referrals/S-101/slots").json()["slots"] if s["clinician_id"] == "C-2")
    out = _reschedule(env, a, other)
    sched.script("rejected")
    assert work(env, sched).rejected == 1
    replacement = view(env, out["replacement"])
    assert replacement["state"] == "cancelled_operational" and replacement["awaiting_source_release"] is False
    assert env.call("GET", "/referrals/S-101").json()["state"] == "ready"  # it used to stay scheduled with no visit
    assert notices(env)["delivered"] == 2
    with env.session() as s:
        kinds = {(n.appointment_id, n.kind) for n in s.execute(select(M.NoticeRow)).scalars()}
    assert (replacement["id"], "cancellation") in kinds


def test_a_refused_first_booking_sends_no_notice_because_the_patient_was_told_nothing(env):
    sched = FakeScheduler()
    env.book("S-101", env.first_slot("S-101", "C-1"))
    sched.script("rejected")
    assert work(env, sched).rejected == 1
    assert notices(env)["delivered"] == 0


def test_a_disputed_visit_cancelled_by_its_owner_is_cancelled_at_the_source_and_announced(env):
    sched = FakeScheduler()
    _, a = confirmed(env, sched)
    notices(env)
    with env.session() as s:
        from homereach.persistence import services as svc
        svc.raise_appointment_exception(s, s.get(M.Appointment, a["id"]), {"x": 1}, {"y": 1}, "worker", NOW, "facts disagree", "c")
        s.commit()
    r = env.call("POST", f"/appointments/{a['id']}/resolve", "recon", json={
        "resolution": "cancel", "resolution_ref": "call-1", "rationale": "agreed with the source", "expected_version": view(env, a)["version"]})
    assert r.status_code == 200 and r.json()["appointment"]["awaiting_source_release"] is True
    assert notices(env)["delivered"] == 1  # it used to be dropped as a repeat of the confirmation
    assert work(env, sched).released == 1 and sched.remote == {}


def test_a_booking_the_source_never_had_is_free_as_soon_as_its_owner_cancels_it(env):
    sched = FakeScheduler()
    a = env.book("S-101", env.first_slot("S-101", "C-1")).json()["appointment"]
    later = timedelta(minutes=30)
    expire_leases(jc(env, NOW + later), claim("job.reconcile", ttl=DAY))
    assert reconcile(env, sched, later)["remote_absent"] == 1
    r = env.call("POST", f"/appointments/{a['id']}/resolve", "recon", json={
        "resolution": "cancel", "resolution_ref": "call-1", "rationale": "no booking there", "expected_version": view(env, a)["version"]})
    assert r.status_code == 200 and r.json()["appointment"]["awaiting_source_release"] is False


@pytest.mark.parametrize("outcome", ["no_show", "service_incomplete"])
def test_a_visit_without_care_lets_a_scheduled_referral_be_booked_again(env, outcome):
    sched = FakeScheduler()
    _, a = confirmed(env, sched)
    body = {"rationale": "no care was given", "expected_version": a["version"]}
    if outcome == "no_show":
        r = env.call("POST", f"/visits/{a['id']}/no-show", "clin1", json={**body, "attempt_log": "knocked twice"})
    else:
        for kind in ("check_in", "check_out"):
            env.call("POST", f"/visits/{a['id']}/check-ins", "clin1", json={"kind": kind, "occurred_at": NOW.isoformat()})
        r = env.call("POST", f"/visits/{a['id']}/service-incomplete", "clin1",
                     json={**body, "reason": "supplies missing", "expected_version": view(env, a)["version"]})
    assert r.status_code == 200 and r.json()["state"] == outcome
    assert r.json()["awaiting_source_release"] is False  # the time was used
    assert env.call("GET", "/referrals/S-101").json()["state"] == "ready"
    assert env.call("GET", "/referrals/S-101/history").json()["items"][-1]["command"] == "reopen_after_missed_visit"
    assert env.book("S-101", env.first_slot("S-101", "C-1")).status_code == 202
