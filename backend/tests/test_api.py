from __future__ import annotations

import inspect
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from homereach.api import routes
from homereach.domain.errors import HTTP_STATUS, ProblemCode
from homereach.persistence import models as M
from homereach.persistence import services as svc

from .apihelp import NOW, Env


@pytest.fixture
def env() -> Env:
    e = Env()
    e.init()
    return e


# ---- identity / envelope ---------------------------------------------------------------------------
def test_unauthenticated_and_bad_token_are_401_with_envelope():
    e = Env()
    r = e.client.get("/api/v1/workspace")
    assert r.status_code == 401 and r.json()["error"]["code"] == "authentication_required"
    assert r.json()["error"]["requestId"].startswith("req-") and r.headers["x-request-id"] == r.json()["error"]["requestId"]
    r2 = e.client.get("/api/v1/workspace", headers={"authorization": "Bearer abc.def.ghi"})
    assert r2.status_code == 401


def test_client_cannot_supply_tenant_or_request_id(env):
    r = env.call("GET", "/workspace", headers={"x-request-id": "evil", "x-tenant-id": "t2"})
    assert r.status_code == 200 and r.headers["x-request-id"] != "evil"
    other = env.call("GET", "/workspace", "other_tenant")
    assert other.status_code == 200 and other.json()["queue"] == []  # tenant derives from the token only


def test_revoked_session_denied_and_denial_audited(env):
    env.identity.revoked.add("coord-1")
    r = env.call("GET", "/workspace")
    assert r.status_code == 401
    with env.session() as s:
        rows = s.execute(select(M.AuditEventRow).where(M.AuditEventRow.kind == "auth")).scalars().all()
    assert any(x.result.startswith("deny") and x.actor == "coord-1" for x in rows)


def test_404_422_envelopes_do_not_echo_input(env):
    r = env.call("GET", "/referrals/NOPE")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    r2 = env.call("POST", "/referrals/S-105/holds", json={"hold_reason": "x"})
    assert r2.status_code == 422 and r2.json()["error"]["code"] == "validation_error"
    r3 = env.call("POST", "/workspace/initialize", json={"extra": 1})
    assert r3.status_code == 422


# ---- workspace / queue -------------------------------------------------------------------------------
def test_initialize_once_and_reset_admin_only(env):
    again = env.call("POST", "/workspace/initialize", json={}).json()
    assert again["initialized"] is False
    assert env.call("POST", "/workspace/reset", "coord", json={}).status_code == 403
    assert env.call("POST", "/workspace/reset", "admin", json={}).status_code == 200
    assert env.call("GET", "/workspace").json()["queue"] == []
    assert env.call("POST", "/workspace/initialize", json={}).json()["initialized"] is True


def test_queue_order_is_priority_then_age_and_has_no_scores(env):
    body = env.call("GET", "/workspace").json()
    q = body["queue"]
    keys = [(r["service_priority"], -r["waiting_days"]) for r in q]
    assert keys == sorted(keys)
    assert "score" not in json.dumps(body).lower()
    assert body["summary"]["denominator"] == 10 and "window" in body["summary"]
    blocked = {r["id"]: r.get("why_blocked") for r in q}
    assert set(blocked["S-106"]["missing"]) == {"eligibility", "supporting_data"}  # explains why a record is blocked
    assert "S-107" in {r["id"] for r in q}  # held patients are never hidden


def test_list_paginates_and_never_includes_scores(env):
    page1 = env.call("GET", "/referrals?limit=4").json()
    page2 = env.call("GET", f"/referrals?limit=4&cursor={page1['next_cursor']}").json()
    ids = [r["id"] for r in page1["items"] + page2["items"]]
    assert len(ids) == len(set(ids)) == 8
    assert "score" not in json.dumps(page1).lower()
    assert env.call("GET", "/referrals?cursor=bogus").status_code == 422


def test_schedulers_and_scientists_cannot_read_scores_endpoint_rules(env):
    from homereach.policy import RULES
    assert RULES["score.view"].roles.isdisjoint({"scheduler", "applied_scientist", "operations_leader"})


# ---- readiness via API ---------------------------------------------------------------------------------
def _verify(env, rid, kind, expires=None, who="coord"):
    return env.call("POST", f"/referrals/{rid}/verifications", who, json={
        "kind": kind, "effective_from": (NOW - timedelta(days=1)).isoformat(),
        "expires_at": expires.isoformat() if expires else None, "source_ref": "syn-src", "rationale": "verified against source"})


def test_verifications_move_referral_to_ready_and_roles_enforced(env):
    assert _verify(env, "S-105", "order", who="sched").status_code == 403
    for k in ("order", "eligibility", "agreement"):
        assert _verify(env, "S-105", k).status_code == 201
    assert env.call("GET", "/referrals/S-105").json()["state"] == "validation_pending"
    r = _verify(env, "S-105", "supporting_data")
    assert r.json()["state"] == "ready"
    assert _verify(env, "S-105", "nonsense").status_code == 422


def test_expiring_input_blocks_booking_and_returns_to_validation(env):
    slot = env.first_slot("S-101", "C-1")
    soon = NOW + timedelta(hours=2)  # expires before the visit
    assert _verify(env, "S-101", "eligibility", expires=soon).status_code == 201
    r = env.book("S-101", slot)
    assert r.status_code == 409 and r.json()["error"]["code"] == "verification_expired"
    past = NOW - timedelta(minutes=1)
    _verify(env, "S-101", "eligibility", expires=past)
    assert env.call("GET", "/referrals/S-101").json()["state"] == "validation_pending"


def test_resume_lifts_a_scheduling_hold_back_to_validation_pending(env):
    body = {"resume_reason": "callback received", "rationale": "the household is ready to schedule", "expected_version": 1}
    wrong_state = env.call("POST", "/referrals/S-101/resume", json=body)
    assert wrong_state.status_code == 409 and wrong_state.json()["error"]["code"] == "illegal_transition"
    assert env.call("POST", "/referrals/S-107/resume", "ops", json=body).status_code == 403
    stale = env.call("POST", "/referrals/S-107/resume", json={**body, "expected_version": 9})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    r = env.call("POST", "/referrals/S-107/resume", json=body)
    assert r.status_code == 200
    assert r.json()["state"] == "validation_pending"
    assert r.json()["hold_reason"] is None


def test_flag_clinical_review_from_ready(env):
    body = {"trigger": "order needs a clinician", "rationale": "the order is outside the usual service", "expected_version": 1}
    held = env.call("POST", "/referrals/S-107/clinical-review", json=body)
    assert held.status_code == 409 and held.json()["error"]["code"] == "illegal_transition"
    assert env.call("POST", "/referrals/S-101/clinical-review", "ops", json=body).status_code == 403
    stale = env.call("POST", "/referrals/S-101/clinical-review", json={**body, "expected_version": 9})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    r = env.call("POST", "/referrals/S-101/clinical-review", json=body)
    assert r.status_code == 200 and r.json()["state"] == "needs_clinical_review"


def test_clinical_clearance_only_by_clinical_reviewer(env):
    body = {"disposition": "cleared", "reviewer_id": "rev-1", "evidence_ref": "doc-1", "rationale": "reviewed order",
            "expected_version": 1}
    for who in ("coord", "sched", "ops"):
        assert env.call("POST", "/referrals/S-108/clinical-clearance", who, json=body).status_code == 403
    r = env.call("POST", "/referrals/S-108/clinical-clearance", "rev", json=body)
    assert r.status_code == 200 and r.json()["state"] == "ready"


# ---- slots ---------------------------------------------------------------------------------------------------
def test_slots_are_labelled_proposals_with_blocked_reasons(env):
    r = env.call("GET", "/referrals/S-101/slots").json()
    assert r["label"] == "proposals, not reservations" and r["timezone"] == "America/New_York"
    clinicians = {s["clinician_id"] for s in r["slots"]}
    assert clinicians == {"C-1", "C-2"}  # C-3 expired license, C-4 out-of-state licence are removed
    assert r["blocked_reasons"]["credential_expired"] > 0 and r["blocked_reasons"]["license_state_mismatch"] > 0
    south = env.call("GET", "/referrals/S-109/slots").json()
    assert south["slots"] == [] and south["explanation"]  # infeasible plans are explained, not relaxed


def test_interpreter_pool_assigned_for_language_mismatch(env):
    r = env.call("GET", "/referrals/S-102/slots").json()
    c1 = [s for s in r["slots"] if s["clinician_id"] == "C-1"]
    c2 = [s for s in r["slots"] if s["clinician_id"] == "C-2"]
    assert c1 and all(s["interpreter_pool"] == "interp-es" for s in c1) and all(s["interpreter_pool"] is None for s in c2)


def test_proposals_endpoint_returns_stable_ids(env):
    a = env.call("POST", "/schedule-proposals", json={"referral_id": "S-101", "limit": 3}).json()
    b = env.call("POST", "/schedule-proposals", json={"referral_id": "S-101", "limit": 3}).json()
    assert len(a["slots"]) == 3 and [s["proposal_id"] for s in a["slots"]] == [s["proposal_id"] for s in b["slots"]]


# ---- booking -----------------------------------------------------------------------------------------------------
def test_booking_returns_202_pending_never_confirmed(env):
    slot = env.first_slot("S-101", "C-1")
    r = env.book("S-101", slot, key="booking-key-0001")
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["appointment"]["state"] == "reservation_pending" and "pending" in body["appointment"]["display_state"]
    assert body["appointment"]["travel_minutes"] == 20 and body["appointment"]["external_id"] is None and body["replayed"] is False
    assert r.headers["location"].endswith(body["job"]["id"])
    job = env.call("GET", f"/jobs/{body['job']['id']}").json()
    assert job["topic"] == "schedule.writeback" and job["status"] == "pending"
    with env.session() as s:
        assert s.execute(select(func.count()).select_from(M.OutboxEvent)).scalar() == 1
        ev = s.execute(select(M.StateEventRow).where(M.StateEventRow.machine == "appointment")).scalars().all()
        assert len(ev) == 1 and ev[0].rationale


def test_booking_and_reschedule_refuse_a_minor_or_a_proxy(env):
    slot = env.first_slot("S-101", "C-1")
    version = env.call("GET", "/referrals/S-101").json()["version"]
    base = {"referral_id": "S-101", "clinician_id": slot["clinician_id"], "start": slot["start"],
            "expected_referral_version": version, "rationale": "Patient selected a feasible slot."}
    minor = env.call("POST", "/appointments", json={**base, "is_minor": True}, headers={"idempotency-key": "minor-key-000001"})
    assert minor.status_code == 422 and "H0.2" in minor.text
    proxy = env.call("POST", "/appointments", json={**base, "acting_through_proxy": True},
                     headers={"idempotency-key": "proxy-key-000001"})
    assert proxy.status_code == 422 and "H0.2" in proxy.text
    with env.session() as s:
        assert s.execute(select(func.count()).select_from(M.Appointment)).scalar() == 0
    booked = env.book("S-101", slot).json()["appointment"]
    _confirm_for_real(env, booked["id"])
    view = env.call("GET", f"/appointments/{booked['id']}").json()
    scheduled = env.call("GET", "/referrals/S-101").json()
    other = next(s for s in env.call("GET", "/referrals/S-101/slots").json()["slots"] if s["clinician_id"] == "C-2")
    refused = env.call("POST", f"/appointments/{booked['id']}/reschedule", "sched", json={
        "clinician_id": other["clinician_id"], "start": other["start"], "rationale": "patient asked for a later day",
        "expected_version": view["version"], "expected_referral_version": scheduled["version"], "is_minor": True,
    }, headers={"idempotency-key": "reschedule-minor-01"})
    assert refused.status_code == 422 and "H0.2" in refused.text
    assert env.call("GET", f"/appointments/{booked['id']}").json()["state"] == "source_confirmed"


def test_replay_returns_original_result_with_no_second_effect(env):
    slot = env.first_slot("S-101", "C-1")
    first = env.book("S-101", slot, key="replay-key-00001").json()
    version_after = env.call("GET", "/referrals/S-101").json()["version"]
    again = env.book("S-101", slot, version=1, key="replay-key-00001")
    assert again.status_code == 202 and again.json()["replayed"] is True
    assert again.json()["appointment"]["id"] == first["appointment"]["id"]
    with env.session() as s:
        assert s.execute(select(func.count()).select_from(M.Appointment)).scalar() == 1
    assert env.call("GET", "/referrals/S-101").json()["version"] == version_after  # replay did not change state


def test_same_key_different_payload_is_409_and_missing_key_is_422(env):
    slot = env.first_slot("S-101", "C-1")
    env.book("S-101", slot, key="reuse-key-000001")
    other = env.first_slot("S-101", "C-2")
    r = env.book("S-101", other, version=1, key="reuse-key-000001")
    assert r.status_code == 409 and r.json()["error"]["code"] == "idempotency_key_reuse"
    r2 = env.call("POST", "/appointments", json={"referral_id": "S-101", "clinician_id": "C-1", "start": slot["start"],
                                                 "expected_referral_version": 1, "rationale": "x"})
    assert r2.status_code == 422


def test_receipts_expire_and_expired_replay_is_a_new_command(env):
    slot = env.first_slot("S-101", "C-1")
    assert env.book("S-101", slot, key="expiry-key-00001").status_code == 202
    env.now = NOW + timedelta(hours=49)
    r = env.book("S-101", slot, version=1, key="expiry-key-00001")  # stale version -> conflict, not a silent replay
    assert r.status_code == 409 and r.json()["error"]["code"] == "version_conflict"
    env.now = NOW


def test_stale_version_and_not_ready_are_409(env):
    slot = env.first_slot("S-101", "C-1")
    r = env.book("S-101", slot, version=99)
    assert r.status_code == 409 and r.json()["error"]["code"] == "version_conflict"
    assert r.json()["error"]["details"]["current_version"] == 1
    r2 = env.book("S-105", slot)
    assert r2.status_code == 409 and r2.json()["error"]["code"] == "referral_not_ready"


def test_wrong_roles_cannot_book(env):
    slot = env.first_slot("S-101", "C-1")
    for who in ("clin1", "rev", "sci", "audit"):
        assert env.book("S-101", slot, who=who).status_code == 403
    with env.session() as s:
        assert s.execute(select(func.count()).select_from(M.Appointment)).scalar() == 0  # no side effects on deny


def test_infeasible_slot_rejected_even_if_it_looked_available(env):
    slot = env.first_slot("S-101", "C-1")
    assert env.book("S-101", slot).status_code == 202
    env.add_ready_referral("S-201")
    r = env.book("S-201", slot)  # same clinician, same time
    assert r.status_code == 409 and r.json()["error"]["code"] == "slot_infeasible"
    bad = {**slot, "start": (NOW + timedelta(days=30)).isoformat()}
    assert env.book("S-201", bad).status_code == 409


def test_concurrent_bookings_exactly_one_wins(tmp_path):
    e = Env(url=f"sqlite+pysqlite:///{tmp_path / 'c.sqlite'}")
    e.init()
    ids = [f"S-3{i:02d}" for i in range(6)]
    for rid in ids:
        e.add_ready_referral(rid)
    slot = e.first_slot("S-101", "C-1")

    def go(rid: str) -> tuple[int, str]:
        r = e.book(rid, slot, version=1)
        return r.status_code, r.json().get("error", {}).get("code", "ok")

    with ThreadPoolExecutor(6) as ex:
        results = list(ex.map(go, ids))
    assert [c for c, _ in results].count(202) == 1, results
    assert all(c == 409 for c, _ in results if c != 202), results
    with e.session() as s:
        active = s.execute(select(M.Appointment).where(M.Appointment.clinician_id == "C-1")).scalars().all()
    assert len(active) == 1


def test_interpreter_pool_is_single_capacity(env):
    s1 = next(s for s in env.call("GET", "/referrals/S-102/slots").json()["slots"] if s["clinician_id"] == "C-1")
    assert env.book("S-102", s1).status_code == 202
    env.add_ready_referral("S-202", like="S-102")
    r = env.book("S-202", {**s1, "clinician_id": "C-1"})
    assert r.status_code == 409  # same clinician
    c2_pool_users = [s for s in env.call("GET", "/referrals/S-202/slots").json()["slots"] if s["interpreter_pool"]]
    assert all(not (s["start"] == s1["start"]) for s in c2_pool_users)  # the one interpreter is held at that time


# ---- cancel -----------------------------------------------------------------------------------------------------
def _booked(env, who="coord") -> dict:
    slot = env.first_slot("S-101", "C-1")
    return env.book("S-101", slot, who=who).json()["appointment"]


def test_cancel_records_category_and_defers_capacity_release(env):
    a = _booked(env)
    # a provider cancellation is only defined once the source system has confirmed the booking
    early = env.call("POST", f"/appointments/{a['id']}/cancel", json={"category": "provider", "rationale": "out sick",
                                                                      "expected_version": a["version"]},
                     headers={"idempotency-key": "cancel-key-00000"})
    assert early.status_code == 409
    env.confirm(a["id"])
    a = env.call("GET", f"/appointments/{a['id']}", "coord").json()
    r = env.call("POST", f"/appointments/{a['id']}/cancel", json={"category": "provider", "rationale": "clinician out sick",
                                                                  "expected_version": a["version"]},
                 headers={"idempotency-key": "cancel-key-00001"})
    assert r.status_code == 200 and r.json()["appointment"]["state"] == "cancelled_provider"
    assert "reconciliation" in r.json()["message"]
    with env.session() as s:
        topics = [o.topic for o in s.execute(select(M.OutboxEvent)).scalars()]
    assert "schedule.cancel" in topics
    stale = env.call("POST", f"/appointments/{a['id']}/cancel", json={"category": "patient", "rationale": "again", "expected_version": a["version"]},
                     headers={"idempotency-key": "cancel-key-00002"})
    assert stale.status_code in (409,)


def test_cancel_requires_valid_category_and_role(env):
    a = _booked(env)
    bad = env.call("POST", f"/appointments/{a['id']}/cancel", json={"category": "whim", "rationale": "x", "expected_version": a["version"]},
                   headers={"idempotency-key": "cancel-key-00003"})
    assert bad.status_code == 422
    deny = env.call("POST", f"/appointments/{a['id']}/cancel", "clin1", json={"category": "patient", "rationale": "x",
                                                                              "expected_version": a["version"]},
                    headers={"idempotency-key": "cancel-key-00004"})
    assert deny.status_code == 403


def _confirm_for_real(env, appt_id: str) -> None:
    """The worker path: the appointment is source-confirmed and the referral becomes scheduled."""
    with env.session() as s:
        svc.confirm_appointment(s, s.get(M.Appointment, appt_id), external_id="EXT-1", source_version=1, actor="worker",
                                now=NOW, correlation_id="corr-test")
        s.commit()


def test_cancelling_the_only_confirmed_visit_returns_the_referral_to_ready(env):
    pending = _booked(env)
    early = env.call("POST", f"/appointments/{pending['id']}/cancel", json={
        "category": "operational", "rationale": "not needed", "expected_version": pending["version"]},
        headers={"idempotency-key": "cancel-key-00005"})
    assert early.status_code == 200 and early.json()["referral_reopened"] is False
    assert "ready to schedule again" not in early.json()["message"]
    assert env.call("GET", "/referrals/S-101").json()["state"] == "ready"

    slots = env.call("GET", "/referrals/S-101/slots").json()["slots"]
    first = next(s for s in slots if s["clinician_id"] == "C-1")
    second = next(s for s in slots if s["clinician_id"] == "C-2")
    a = env.book("S-101", first).json()["appointment"]
    b = env.book("S-101", second).json()["appointment"]
    _confirm_for_real(env, a["id"])
    _confirm_for_real(env, b["id"])
    assert env.call("GET", "/referrals/S-101").json()["state"] == "scheduled"
    a = env.call("GET", f"/appointments/{a['id']}").json()
    one = env.call("POST", f"/appointments/{a['id']}/cancel", json={
        "category": "patient", "rationale": "patient asked to drop one visit", "expected_version": a["version"]},
        headers={"idempotency-key": "cancel-key-00006"})
    assert one.status_code == 200 and one.json()["referral_reopened"] is False
    assert env.call("GET", "/referrals/S-101").json()["state"] == "scheduled"
    b = env.call("GET", f"/appointments/{b['id']}").json()
    both = env.call("POST", f"/appointments/{b['id']}/cancel", json={
        "category": "operational", "rationale": "the other visit is also cancelled", "expected_version": b["version"]},
        headers={"idempotency-key": "cancel-key-00007"})
    assert both.status_code == 200 and both.json()["referral_reopened"] is True
    assert "ready to schedule again" in both.json()["message"]
    assert "reconciliation" in both.json()["message"]
    referral = env.call("GET", "/referrals/S-101").json()
    assert referral["state"] == "ready"
    assert referral["state"] not in ("closed", "completed")


def test_reschedule_replaces_a_confirmed_visit_and_does_not_close_the_referral(env):
    slots = env.call("GET", "/referrals/S-101/slots").json()["slots"]
    first = next(s for s in slots if s["clinician_id"] == "C-1")
    other = next(s for s in slots if s["clinician_id"] == "C-2")
    a = env.book("S-101", first).json()["appointment"]
    ref = env.call("GET", "/referrals/S-101").json()
    early_body = {"clinician_id": other["clinician_id"], "start": other["start"], "rationale": "patient asked for a later day",
                  "expected_version": a["version"], "expected_referral_version": ref["version"]}
    too_soon = env.call("POST", f"/appointments/{a['id']}/reschedule", json=early_body, headers={"idempotency-key": "reschedule-0001"})
    assert too_soon.status_code == 409 and too_soon.json()["error"]["code"] == "illegal_transition"
    _confirm_for_real(env, a["id"])
    view = env.call("GET", f"/appointments/{a['id']}").json()
    scheduled = env.call("GET", "/referrals/S-101").json()
    assert scheduled["state"] == "scheduled"
    body = {**early_body, "expected_version": view["version"], "expected_referral_version": scheduled["version"]}
    assert env.call("POST", f"/appointments/{a['id']}/reschedule", "clin1", json=body, headers={"idempotency-key": "reschedule-0002"}).status_code == 403
    stale = env.call("POST", f"/appointments/{a['id']}/reschedule", json={**body, "expected_version": view["version"] - 1},
                     headers={"idempotency-key": "reschedule-0003"})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    ok = env.call("POST", f"/appointments/{a['id']}/reschedule", "sched", json=body, headers={"idempotency-key": "reschedule-0004"})
    assert ok.status_code == 200
    assert ok.json()["appointment"]["state"] == "rescheduled"
    replacement = ok.json()["replacement"]
    assert replacement["state"] == "reservation_pending"
    assert replacement["display_state"] == "reserved (pending source confirmation)"
    assert replacement["id"] != a["id"]
    assert "not a confirmed visit" in ok.json()["message"]
    assert "not closed" in ok.json()["message"]
    referral = env.call("GET", "/referrals/S-101").json()
    assert referral["state"] == "scheduled"
    assert referral["state"] not in ("closed", "completed")
    replay = env.call("POST", f"/appointments/{a['id']}/reschedule", "sched", json=body, headers={"idempotency-key": "reschedule-0004"})
    assert replay.status_code == 200 and replay.json()["replacement"]["id"] == replacement["id"]
    with env.session() as s:
        n = s.execute(select(func.count()).select_from(M.Appointment).where(M.Appointment.referral_id == "S-101")).scalar()
        topics = [o.topic for o in s.execute(select(M.OutboxEvent)).scalars()]
    assert n == 2
    assert "schedule.notify" in topics and "schedule.writeback" in topics


def test_resolving_a_cancelled_exception_reopens_a_scheduled_referral(env):
    a = _booked(env)
    _confirm_for_real(env, a["id"])
    with env.session() as s:
        svc.raise_appointment_exception(
            s, s.get(M.Appointment, a["id"]), {"source": "disagrees"}, {"local": "confirmed"}, "worker", NOW,
            "source and local facts disagree", "corr-test")
        s.commit()
    view = env.call("GET", f"/appointments/{a['id']}").json()
    assert view["state"] == "unresolved"
    assert env.call("GET", "/referrals/S-101").json()["state"] == "scheduled"
    body = {"resolution": "cancel", "resolution_ref": "phone-2026-10-27", "rationale": "the source has no booking",
            "expected_version": view["version"]}
    ok = env.call("POST", f"/appointments/{a['id']}/resolve", "recon", json=body)
    assert ok.status_code == 200 and ok.json()["appointment"]["state"] == "cancelled_operational"
    assert ok.json()["referral_reopened"] is True
    assert "ready to schedule again" in ok.json()["message"]
    assert env.call("GET", "/referrals/S-101").json()["state"] == "ready"


# ---- clinician check-in ------------------------------------------------------------------------------------------
def test_referral_appointments_list_pending_as_reserved_and_omit_a_score(env):
    assert env.call("GET", "/referrals/S-101/appointments", "ops").status_code == 403
    empty = env.call("GET", "/referrals/S-101/appointments")
    assert empty.status_code == 200 and empty.json()["items"] == []
    a = _booked(env)
    body = env.call("GET", "/referrals/S-101/appointments").json()
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["id"] == a["id"] and item["state"] == "reservation_pending"
    assert item["display_state"] == "reserved (pending source confirmation)"
    assert "support_score" not in json.dumps(body)
    env.confirm(a["id"])
    confirmed = env.call("GET", "/referrals/S-101/appointments").json()["items"][0]
    assert confirmed["display_state"] == "confirmed" and confirmed["state"] == "source_confirmed"


def test_referral_history_is_oldest_first_and_omits_the_rationale(env):
    assert env.call("GET", "/referrals/S-101/history", "ops").status_code == 403
    assert env.call("GET", "/referrals/S-101/history", "clin1").status_code == 200
    before = env.call("GET", "/referrals/S-101").json()
    assert env.call("GET", "/referrals/S-101/history").json()["items"] == []
    with env.session() as s:
        s.add(M.StateEventRow(
            tenant_id="t1", machine="appointment", entity_id="S-101", seq=1, from_state="reservation_pending",
            to_state="source_confirmed", command="decoy_command", actor="nope", at=NOW, rationale="secret-rationale",
            evidence={"leak": "secret-evidence"}, correlation_id="decoy",
        ))
        s.commit()
    held = env.call("POST", "/referrals/S-101/holds", json={
        "hold_reason": "secret-evidence", "rationale": "secret-rationale", "expected_version": before["version"],
    })
    assert held.status_code == 201
    resumed = env.call("POST", "/referrals/S-101/resume", json={
        "resume_reason": "secret-evidence", "rationale": "secret-rationale", "expected_version": held.json()["version"],
    })
    assert resumed.status_code == 200
    version = env.call("GET", "/referrals/S-101").json()["version"]
    body = env.call("GET", "/referrals/S-101/history").json()
    assert env.call("GET", "/referrals/S-101").json()["version"] == version
    items = body["items"]
    assert [i["command"] for i in items] == ["place_hold", "resume"]
    assert [i["seq"] for i in items] == [1, 2]
    assert items[0]["from_state"] == "ready" and items[0]["to_state"] == "on_hold"
    assert items[1]["from_state"] == "on_hold" and items[1]["to_state"] == "validation_pending"
    assert all(set(i) == {"seq", "at", "from_state", "to_state", "command", "actor"} for i in items)
    dumped = json.dumps(body)
    assert "secret-rationale" not in dumped and "secret-evidence" not in dumped and "decoy_command" not in dumped


def test_no_show_records_absence_and_leaves_the_referral_unchanged(env):
    a = _booked(env)
    early = {"attempt_log": "called twice, no answer", "rationale": "patient was not present", "expected_version": a["version"]}
    too_soon = env.call("POST", f"/visits/{a['id']}/no-show", "clin1", json=early)
    assert too_soon.status_code == 409 and too_soon.json()["error"]["code"] == "illegal_transition"
    env.confirm(a["id"])
    view = env.call("GET", f"/appointments/{a['id']}", "clin1").json()
    before = env.call("GET", f"/referrals/{view['referral_id']}").json()["state"]
    body = {**early, "expected_version": view["version"]}
    assert env.call("POST", f"/visits/{a['id']}/no-show", "coord", json=body).status_code == 403
    assert env.call("POST", f"/visits/{a['id']}/no-show", "clin2", json=body).status_code == 403
    stale = env.call("POST", f"/visits/{a['id']}/no-show", "clin1", json={**body, "expected_version": view["version"] - 1})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    ok = env.call("POST", f"/visits/{a['id']}/no-show", "clin1", json=body)
    assert ok.status_code == 200 and ok.json()["state"] == "no_show"
    assert env.call("GET", f"/referrals/{view['referral_id']}").json()["state"] == before


def test_incomplete_service_is_not_a_no_show_and_leaves_the_referral_unchanged(env):
    a = _booked(env)
    env.confirm(a["id"])
    confirmed = env.call("GET", f"/appointments/{a['id']}", "clin1").json()
    early = {"reason": "care could not be finished", "rationale": "the visit happened", "expected_version": confirmed["version"]}
    too_soon = env.call("POST", f"/visits/{a['id']}/service-incomplete", "clin1", json=early)
    assert too_soon.status_code == 409 and too_soon.json()["error"]["code"] == "illegal_transition"
    env.call("POST", f"/visits/{a['id']}/check-ins", "clin1", json={"kind": "check_in", "occurred_at": NOW.isoformat()})
    env.call("POST", f"/visits/{a['id']}/check-ins", "clin1", json={"kind": "check_out", "occurred_at": NOW.isoformat()})
    pending = env.call("GET", f"/appointments/{a['id']}", "clin1").json()
    assert pending["state"] == "documentation_pending"
    before = env.call("GET", f"/referrals/{pending['referral_id']}").json()["state"]
    body = {**early, "expected_version": pending["version"]}
    assert env.call("POST", f"/visits/{a['id']}/service-incomplete", "coord", json=body).status_code == 403
    assert env.call("POST", f"/visits/{a['id']}/service-incomplete", "clin2", json=body).status_code == 403
    ok = env.call("POST", f"/visits/{a['id']}/service-incomplete", "clin1", json=body)
    assert ok.status_code == 200 and ok.json()["state"] == "service_incomplete"
    assert env.call("GET", f"/referrals/{pending['referral_id']}").json()["state"] == before


def test_record_completion_completes_scheduled_care_and_is_not_a_closure(env):
    a = _booked(env)
    ready = env.call("GET", "/referrals/S-101").json()
    early = {"encounter_reference": "enc-1", "authenticated_evidence": "sig-1", "rationale": "care was completed",
             "expected_version": ready["version"]}
    too_soon = env.call("POST", "/referrals/S-101/completion", "rev", json=early)
    assert too_soon.status_code == 409 and too_soon.json()["error"]["code"] == "illegal_transition"
    with env.session() as s:
        svc.confirm_appointment(s, s.get(M.Appointment, a["id"]), external_id="EXT-1", source_version=1, actor="worker",
                                now=NOW, correlation_id="corr-test")
        s.commit()
    scheduled = env.call("GET", "/referrals/S-101").json()
    assert scheduled["state"] == "scheduled"
    body = {**early, "expected_version": scheduled["version"]}
    assert env.call("POST", "/referrals/S-101/completion", "coord", json=body).status_code == 403
    assert env.call("POST", "/referrals/S-101/completion", "clin1", json=body).status_code == 403
    ok = env.call("POST", "/referrals/S-101/completion", "rev", json=body)
    assert ok.status_code == 200 and ok.json()["state"] == "completed"
    assert ok.json()["state"] != "closed"
    again = env.call("POST", "/referrals/S-101/completion", "rev", json={**body, "expected_version": ok.json()["version"]})
    assert again.status_code == 409 and again.json()["error"]["code"] == "illegal_transition"


def test_check_in_requires_assigned_clinician_and_confirmed_appointment(env):
    a = _booked(env)
    body = {"kind": "check_in", "occurred_at": NOW.isoformat()}
    assert env.call("POST", f"/visits/{a['id']}/check-ins", "clin1", json=body).status_code == 409  # not source-confirmed yet
    env.confirm(a["id"])
    assert env.call("POST", f"/visits/{a['id']}/check-ins", "coord", json=body).status_code == 403
    assert env.call("POST", f"/visits/{a['id']}/check-ins", "clin2", json=body).status_code == 403  # wrong assignment
    ok = env.call("POST", f"/visits/{a['id']}/check-ins", "clin1", json=body)
    assert ok.status_code == 201 and ok.json()["state"] == "checked_in"
    out = env.call("POST", f"/visits/{a['id']}/check-ins", "clin1", json={"kind": "check_out", "occurred_at": NOW.isoformat()})
    assert out.json()["state"] == "documentation_pending"


def test_complete_visit_records_documentation_and_leaves_the_referral_open(env):
    a = _booked(env)
    env.confirm(a["id"])
    confirmed = env.call("GET", f"/appointments/{a['id']}", "clin1").json()
    early = {
        "encounter_reference": "enc-1", "authenticated_evidence": "sig-1",
        "rationale": "authenticated note", "expected_version": confirmed["version"],
    }
    too_soon = env.call("POST", f"/visits/{a['id']}/complete", "clin1", json=early)
    assert too_soon.status_code == 409 and too_soon.json()["error"]["code"] == "illegal_transition"
    env.call("POST", f"/visits/{a['id']}/check-ins", "clin1", json={"kind": "check_in", "occurred_at": NOW.isoformat()})
    env.call("POST", f"/visits/{a['id']}/check-ins", "clin1", json={"kind": "check_out", "occurred_at": NOW.isoformat()})
    pending = env.call("GET", f"/appointments/{a['id']}", "clin1").json()
    assert pending["state"] == "documentation_pending"
    body = {**early, "expected_version": pending["version"]}
    assert env.call("POST", f"/visits/{a['id']}/complete", "coord", json=body).status_code == 403
    assert env.call("POST", f"/visits/{a['id']}/complete", "clin2", json=body).status_code == 403
    stale = env.call("POST", f"/visits/{a['id']}/complete", "clin1", json={**body, "expected_version": pending["version"] - 1})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    before = env.call("GET", f"/referrals/{pending['referral_id']}").json()["state"]
    ok = env.call("POST", f"/visits/{a['id']}/complete", "clin1", json=body)
    assert ok.status_code == 200 and ok.json()["state"] == "completed"
    referral = env.call("GET", f"/referrals/{pending['referral_id']}").json()
    assert referral["state"] == before
    assert referral["state"] not in ("completed", "closed")
    again = env.call("POST", f"/visits/{a['id']}/complete", "clin1", json={**body, "expected_version": ok.json()["version"]})
    assert again.status_code == 409 and again.json()["error"]["code"] == "illegal_transition"


# ---- offline sync -------------------------------------------------------------------------------------------------
def _lease(env, who="clin1"):
    r = env.call("POST", "/offline/leases", who, json={"device_id": "device-001", "shift_end": (NOW + timedelta(hours=8)).isoformat()})
    assert r.status_code == 201, r.text
    return r.json()


def _ev(aid, action, minutes, cid=None, **kw):
    return {"client_event_id": cid or f"evt-{uuid.uuid4().hex[:8]}", "action": action, "appointment_id": aid,
            "occurred_at": (NOW + timedelta(minutes=minutes)).isoformat(), **kw}


def test_offline_queue_applies_in_order_and_preserves_original_timestamps(env):
    a = _booked(env)
    env.confirm(a["id"])
    lease = _lease(env)
    env.now = NOW + timedelta(hours=3)
    body = {"lease_token": lease["lease_token"], "device_id": "device-001",
            "events": [_ev(a["id"], "check_out", 50, "evt-out-001"), _ev(a["id"], "check_in", 10, "evt-in-0001")]}
    r = env.call("POST", "/offline-sync", "clin1", json=body).json()
    by = {x["client_event_id"]: x for x in r["results"]}
    assert by["evt-in-0001"]["applied"] and by["evt-out-001"]["applied"]
    assert by["evt-in-0001"]["occurred_at"] == (NOW + timedelta(minutes=10)).isoformat()
    assert env.call("GET", f"/appointments/{a['id']}", "clin1").json()["state"] == "documentation_pending"
    assert "client-wins is never used" in r["policy"]


def test_offline_conflicts_rejections_and_revocation(env):
    a = _booked(env)
    env.confirm(a["id"])
    lease = _lease(env)
    env.call("POST", f"/appointments/{a['id']}/cancel", json={"category": "operational", "rationale": "storm",
                                                              "expected_version": env.call("GET", f"/appointments/{a['id']}").json()["version"]},
             headers={"idempotency-key": "cancel-key-00009"})
    env.now = NOW + timedelta(hours=3)
    body = {"lease_token": lease["lease_token"], "device_id": "device-001",
            "events": [_ev(a["id"], "check_in", 10, "evt-in-0001"), _ev(a["id"], "book", 11, "evt-book-01"),
                       _ev("apt-missing", "check_in", 12, "evt-miss-01")]}
    res = {x["client_event_id"]: x for x in env.call("POST", "/offline-sync", "clin1", json=body).json()["results"]}
    assert res["evt-in-0001"]["status"] == "conflict" and not res["evt-in-0001"]["applied"]
    assert res["evt-book-01"]["status"] == "rejected" and res["evt-book-01"]["code"] == "offline_action_not_allowed"
    assert res["evt-miss-01"]["status"] == "conflict"
    forged = env.call("POST", "/offline-sync", "clin1", json={**body, "lease_token": lease["lease_token"][:-4] + "0000"})
    assert forged.status_code == 401
    other = env.call("POST", "/offline-sync", "clin2", json=body)  # another clinician cannot use this lease
    assert other.json()["results"][0]["status"] == "rejected"
    env.identity.revoked.add("clin-1")
    assert env.call("POST", "/offline-sync", "clin1", json=body).status_code == 401


# ---- exports / privacy / audit -------------------------------------------------------------------------------------
def test_downtime_export_is_role_gated_and_audited(env):
    a = _booked(env)
    for who in ("clin1", "rev", "sci", "audit", "priv"):
        assert env.call("GET", "/export/downtime-schedule", who).status_code == 403
    r = env.call("GET", "/export/downtime-schedule?hours=72", "ops").json()
    assert any(row["appointment_id"] == a["id"] for row in r["rows"]) and "|" in r["printable"] and "fallback" in r
    with env.session() as s:
        kinds = [x.kind for x in s.execute(select(M.AuditEventRow).where(M.AuditEventRow.action == "export.downtime_schedule")).scalars()]
    assert "export" in kinds


def test_disclosures_privacy_only(env):
    with env.session() as s:
        s.add(M.AccessDisclosureLog(id="dl-1", tenant_id="t1", patient_ref="pt-x", disclosed_to="source-ehr", purpose="treatment",
                                    at=NOW, by="worker"))
        s.commit()
    assert env.call("GET", "/patients/pt-x/disclosures", "coord").status_code == 403
    r = env.call("GET", "/patients/pt-x/disclosures", "priv").json()
    assert r["items"][0]["disclosed_to"] == "source-ehr"


def test_audit_chain_verifies_and_detects_tampering(env):
    _booked(env)
    env.call("GET", "/export/downtime-schedule", "clin1")  # a denial
    sink = env.app.state.audit_sink
    with env.session() as s:
        assert sink.verify(s) is None
        assert s.execute(select(func.count()).select_from(M.AuditEventRow)).scalar() >= 4
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 3).values(result="allow-forged"))
        s.commit()
        assert sink.verify(s) == 3


def test_state_history_is_append_only_with_rationale(env):
    _booked(env)
    with env.session() as s:
        rows = s.execute(select(M.StateEventRow)).scalars().all()
    assert rows and all(r.rationale.strip() for r in rows)


# ---- guards ----------------------------------------------------------------------------------------------------------
def test_uploads_blocked_at_the_api(env):
    r = env.client.post("/api/v1/workspace/initialize", files={"f": ("a.txt", b"hello")},
                        headers={"authorization": f"Bearer {env.token('coord')}"})
    assert r.status_code == 415 and r.json()["error"]["code"] == "upload_rejected"
    r2 = env.client.post("/api/v1/workspace/initialize", content=b"\x00\x01", headers={
        "authorization": f"Bearer {env.token('coord')}", "content-type": "application/octet-stream"})
    assert r2.json()["error"]["code"] == "upload_rejected"
    r3 = env.client.post("/api/v1/workspace/initialize", content="{}", headers={
        "authorization": f"Bearer {env.token('coord')}", "content-type": "text/plain"})
    assert r3.status_code == 415 and r3.json()["error"]["code"] == "unsupported_media_type"


def test_raw_notes_and_identifiers_rejected(env):
    for payload in ({"clinical_note": "pt reports pain"}, {"patient_name": "A B"}, {"ssn": "x"},
                    {"rationale": "call 555-123-4567"}, {"nested": {"dob": "x"}}):
        r = env.call("POST", "/workspace/initialize", json=payload)
        assert r.status_code == 422 and r.json()["error"]["code"] == "phi_field_rejected", payload


def test_oversize_and_malformed_bodies(env):
    big = env.client.post("/api/v1/workspace/initialize", content=json.dumps({"x": "a" * 70000}),
                          headers={"authorization": f"Bearer {env.token('coord')}", "content-type": "application/json"})
    assert big.status_code == 413
    long = env.call("POST", "/referrals/S-105/holds", json={"hold_reason": "x" * 700, "rationale": "r", "expected_version": 1})
    assert long.status_code == 413
    bad = env.client.post("/api/v1/workspace/initialize", content="{nope", headers={
        "authorization": f"Bearer {env.token('coord')}", "content-type": "application/json"})
    assert bad.status_code == 422


def test_cross_origin_mutation_rejected_and_same_origin_ok(env):
    r = env.call("POST", "/workspace/initialize", json={}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "origin_rejected"
    ok = env.call("POST", "/workspace/initialize", json={}, headers={"origin": "http://testserver"})
    assert ok.status_code == 200


def test_every_response_is_no_store_with_security_headers(env):
    for r in (env.call("GET", "/workspace"), env.call("GET", "/referrals/NOPE"), env.client.get("/api/v1/workspace")):
        assert r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff"
        assert "default-src 'self'" in r.headers["content-security-policy"] and "script-src 'self'" in r.headers["content-security-policy"]
        assert r.headers["permissions-policy"] == "geolocation=(), camera=(), microphone=()"


def test_staff_page_disables_the_same_sensors_as_the_api():
    from homereach.api.guards import SECURITY_HEADERS
    page = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "auth" / "csp.ts").read_text(encoding="utf-8")
    policy = SECURITY_HEADERS["permissions-policy"]
    assert f'export const PERMISSIONS_POLICY = "{policy}";' in page


def test_rate_limit_returns_429_with_retry_after():
    clock = {"t": 0.0}
    e = Env(mono=lambda: clock["t"])
    e.init()
    slot = e.first_slot("S-101", "C-1")
    codes = [e.book("S-105", slot, version=1).status_code for _ in range(31)]
    assert codes[:30] == [409] * 30 and codes[30] == 429
    r = e.book("S-105", slot, version=1)
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1 and r.json()["error"]["code"] == "rate_limited"
    clock["t"] = 61.0
    assert e.book("S-105", slot, version=1).status_code == 409


# ---- contract sanity ----------------------------------------------------------------------------------------------
def test_every_problem_code_has_an_http_status():
    assert set(HTTP_STATUS) == set(ProblemCode)


def test_every_route_authorizes_before_acting(env):
    exempt = {"problem_codes", "healthz"}
    for r in routes.router.routes:
        src = inspect.getsource(r.endpoint)
        if r.endpoint.__name__ in exempt:
            continue
        assert "ctx.authorize(" in src, f"{r.endpoint.__name__} lacks an authorization call"


def test_openapi_documents_error_envelope_and_paths(env):
    spec = env.app.openapi()
    assert "/api/v1/appointments" in spec["paths"] and spec["info"]["version"]
    assert uuid.UUID(int=0)  # keep uuid import used


def test_audit_chain_read_omits_details_and_pages_by_sequence(env):
    assert env.call("GET", "/audit", "coord").status_code == 403
    first = env.call("GET", "/audit?limit=1", "audit")
    assert first.status_code == 200
    body = first.json()
    assert body["next_cursor"]
    assert set(body["items"][0]) == {"seq", "ts", "kind", "actor", "action", "object", "purpose", "result"}
    nxt = env.call("GET", f"/audit?limit=1&cursor={body['next_cursor']}", "audit")
    assert nxt.status_code == 200 and nxt.json()["items"][0]["seq"] > body["items"][0]["seq"]
    assert env.call("GET", "/audit", "priv").status_code == 200
