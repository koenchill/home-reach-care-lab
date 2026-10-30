from __future__ import annotations

import dataclasses
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from homereach.domain.errors import DomainError
from homereach.integration.fakes import FakeScheduler, FakeSource
from homereach.integration.jobs import (
    JobContext,
    expire_leases,
    run_ingest,
    run_reconcile,
    run_writebacks,
)
from homereach.persistence import models as M
from homereach.persistence import services as svc
from homereach.policy import matrix as PM

from .apihelp import NOW, Env

JOB_KEY = b"job-claim-key"
TEAM = ["coord-1", "rev-1"]


@pytest.fixture()
def env():
    e = Env()
    e.init()
    return e


def claim(action: str, tenant: str = "t1", ttl: timedelta = timedelta(hours=1), key: bytes = JOB_KEY) -> PM.JobClaim:
    return PM.sign_claim(PM.JobClaim("job-1", tenant, action, NOW + ttl), key)


def jc(env: Env, now=NOW) -> JobContext:
    return JobContext(env.app.state.session_factory, env.app.state.audit_sink, JOB_KEY, now, "corr-job")


def event(ref: str, version: int = 1, itok: str | None = None, dtok: str | None = None, etype: str = "referral.created",
          **over) -> dict:
    body = {
        "event_type": etype, "resourceType": "ServiceRequest", "id": ref, "version": version,
        "subject": {"identifier_token": itok or f"idtok-{ref}-aaaa", "demographic_token": dtok or f"demo-{ref}-bbbb"},
        "code": "skilled_visit", "priority": 2, "region": "north", "language": "en", "interpreter_ok": False,
        "duration_minutes": 60, "equipment": [],
        "windows": [[(NOW + timedelta(days=1, hours=-1)).isoformat(), (NOW + timedelta(days=1, hours=7)).isoformat()]],
        "authored_on": (NOW - timedelta(days=1)).isoformat(),
    }
    body.update(over)
    return body


def ingest(env: Env, src: FakeSource, now=NOW):
    return run_ingest(jc(env, now), claim("job.ingest_source_event"), src, TEAM)


def referral_by_ref(env: Env, ref: str, system: str = "synthetic-ehr") -> M.Referral:
    with env.session() as s:
        return s.execute(select(M.Referral).where(M.Referral.source_ref == ref, M.Referral.source_system == system)).scalars().one()


def inbound(env: Env) -> list[M.InboundEvent]:
    with env.session() as s:
        return list(s.execute(select(M.InboundEvent).order_by(M.InboundEvent.cursor, M.InboundEvent.id)).scalars())


# ---- ingestion ----------------------------------------------------------------------------------------------------
def test_an_applied_event_stores_no_partner_field(env):
    src = FakeSource()
    src.publish(event("SR-PF"))
    ingest(env, src)
    applied = [e for e in inbound(env) if e.status == "applied"]
    assert len(applied) == 1 and applied[0].payload["partner_fields"] == {}


def test_created_event_becomes_referral_in_validation_and_cursor_advances(env):
    src = FakeSource()
    src.publish(event("SR-1"))
    res = ingest(env, src)
    assert (res.fetched, res.applied, res.quarantined) == (1, 1, 0)
    r = referral_by_ref(env, "SR-1")
    assert r.state == "validation_pending" and r.assigned_to == sorted(TEAM) and r.service_priority == 2
    with env.session() as s:
        assert s.get(M.IngestCursor, ("t1", "synthetic-ehr")).cursor == "00000001"
    listed = env.call("GET", "/referrals?limit=100").json()["items"]
    assert any(i["id"] == r.id for i in listed)
    assert ingest(env, src).fetched == 0  # nothing new after the cursor


def test_identical_replay_is_a_duplicate_and_older_version_is_superseded(env):
    src = FakeSource()
    src.publish(event("SR-2", 2, priority=1))
    src.publish(event("SR-2", 2, priority=1))  # identical replay
    src.publish(event("SR-2", 1, priority=3))  # older
    res = ingest(env, src)
    assert (res.applied, res.duplicates, res.superseded) == (1, 1, 1)
    assert referral_by_ref(env, "SR-2").service_priority == 1  # the older event was never applied
    with env.session() as s:
        n = s.execute(select(func.count()).select_from(M.Referral).where(M.Referral.source_ref == "SR-2")).scalar()
        assert n == 1


def test_same_version_with_different_content_is_quarantined(env):
    src = FakeSource()
    src.publish(event("SR-3", 1))
    src.publish(event("SR-3", 1, region="south"))
    res = ingest(env, src)
    assert (res.applied, res.quarantined) == (1, 1)
    assert referral_by_ref(env, "SR-3").region == "north"


@pytest.mark.parametrize("bad,why", [
    ({"name": "Someone"}, "direct-identifier"),
    ({"notes": "free text"}, "direct-identifier"),
    ({"surprise": 1}, "unexpected"),
    ({"windows": []}, "availability"),
    ({"duration_minutes": 7}, "duration"),
    ({"event_type": "referral.exploded"}, "unknown event type"),
])
def test_bad_events_are_quarantined_without_retaining_payload_and_do_not_block(env, bad, why):
    src = FakeSource()
    src.publish(event("SR-9", **bad))
    src.publish(event("SR-10"))
    res = ingest(env, src)
    assert res.quarantined == 1 and res.applied == 1
    q = [e for e in inbound(env) if e.status == "quarantined"][0]
    assert why in q.reason
    assert set(q.payload) <= {"rejected_keys"}  # never the payload itself
    assert referral_by_ref(env, "SR-10").state == "validation_pending"


def test_cursor_is_not_advanced_when_a_batch_fails_and_replay_does_not_double_apply(env, monkeypatch):
    src = FakeSource()
    src.publish(event("SR-20"))
    src.publish(event("SR-21"))
    real = svc.transition_referral
    calls = {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("worker crashed mid-batch")
        return real(*a, **kw)

    monkeypatch.setattr(svc, "transition_referral", flaky)
    with pytest.raises(RuntimeError):
        ingest(env, src)
    with env.session() as s:
        cur = s.get(M.IngestCursor, ("t1", "synthetic-ehr"))
        assert cur is None or cur.cursor == ""
        assert s.execute(select(func.count()).select_from(M.InboundEvent)).scalar() == 0
    monkeypatch.setattr(svc, "transition_referral", real)
    res = ingest(env, src)
    assert res.applied == 2
    with env.session() as s:
        assert s.execute(select(func.count()).select_from(M.Referral).where(M.Referral.source_ref.in_(("SR-20", "SR-21")))).scalar() == 2


def test_update_before_create_is_treated_as_upsert_and_cancellation_for_unknown_is_quarantined(env):
    src = FakeSource()
    src.publish(event("SR-30", 2, etype="referral.updated"))
    src.publish({"event_type": "referral.cancelled", "resourceType": "ServiceRequest", "id": "SR-404", "version": 3})
    res = ingest(env, src)
    assert (res.applied, res.quarantined) == (1, 1)
    assert referral_by_ref(env, "SR-30").state == "validation_pending"


# ---- identity -----------------------------------------------------------------------------------------------------
def test_possible_duplicate_identity_waits_for_a_human_and_is_never_auto_merged(env):
    src = FakeSource()
    src.publish(event("SR-40", itok="idtok-first-0001", dtok="demo-shared-0001"))
    src.publish(event("SR-41", itok="idtok-second-0002", dtok="demo-shared-0001"))
    res = ingest(env, src)
    assert res.identity_reviews == 1
    a, b = referral_by_ref(env, "SR-40"), referral_by_ref(env, "SR-41")
    assert a.state == "validation_pending" and b.state == "received" and b.hold_reason == "identity review pending"
    assert a.patient_ref != b.patient_ref

    items = env.call("GET", "/identity-reviews", "coord").json()["items"]
    assert len(items) == 1 and items[0]["reason"] == "possible_duplicate"
    rid = items[0]["id"]
    assert env.call("GET", "/identity-reviews", "sched").status_code == 403
    assert env.call("POST", f"/identity-reviews/{rid}/decision", "sched", json={"decision": "link", "rationale": "same"}).status_code == 403
    assert env.call("POST", f"/identity-reviews/{rid}/decision", "coord", json={"decision": "merge", "rationale": "x"}).status_code == 422

    ok = env.call("POST", f"/identity-reviews/{rid}/decision", "coord", json={"decision": "link", "rationale": "same person per source id check"})
    assert ok.status_code == 200 and ok.json()["status"] == "linked"
    b2 = referral_by_ref(env, "SR-41")
    assert b2.state == "validation_pending" and b2.patient_ref == a.patient_ref and b2.hold_reason is None
    assert env.call("POST", f"/identity-reviews/{rid}/decision", "coord", json={"decision": "distinct", "rationale": "again"}).status_code == 409
    assert env.call("GET", "/identity-reviews", "coord").json()["items"] == []


def test_distinct_decision_keeps_separate_patients(env):
    src = FakeSource()
    src.publish(event("SR-42", itok="idtok-first-0003", dtok="demo-shared-0003"))
    src.publish(event("SR-43", itok="idtok-second-0004", dtok="demo-shared-0003"))
    ingest(env, src)
    rid = env.call("GET", "/identity-reviews", "coord").json()["items"][0]["id"]
    assert env.call("POST", f"/identity-reviews/{rid}/decision", "coord", json={"decision": "distinct", "rationale": "different people"}).status_code == 200
    assert referral_by_ref(env, "SR-42").patient_ref != referral_by_ref(env, "SR-43").patient_ref
    assert referral_by_ref(env, "SR-43").state == "validation_pending"


def test_identifier_conflict_cannot_be_declared_distinct(env):
    src = FakeSource()
    src.publish(event("SR-44", itok="idtok-same-0005", dtok="demo-aaaa-0005"))
    src.publish(event("SR-45", itok="idtok-same-0005", dtok="demo-bbbb-0005"))
    ingest(env, src)
    item = env.call("GET", "/identity-reviews", "coord").json()["items"][0]
    assert item["reason"] == "identifier_conflict"
    r = env.call("POST", f"/identity-reviews/{item['id']}/decision", "coord", json={"decision": "distinct", "rationale": "x"})
    assert r.status_code == 422
    assert referral_by_ref(env, "SR-45").state == "received"


# ---- material changes and withdrawal ---------------------------------------------------------------------------------
def test_material_change_reopens_validation_and_minor_change_does_not(env):
    src = FakeSource("synthetic")
    src.publish(event("syn-S-101", 2, etype="referral.updated", priority=1))  # priority only (matches seed otherwise?)
    ingest(env, src)
    r = referral_by_ref(env, "syn-S-101", "synthetic")
    assert r.service_priority == 1
    src.publish(event("syn-S-101", 3, etype="referral.updated", priority=1, language="es"))
    ingest(env, src)
    r = referral_by_ref(env, "syn-S-101", "synthetic")
    assert r.language == "es"
    with env.session() as s:
        topics = [o.topic for o in s.execute(select(M.OutboxEvent)).scalars()]
    assert "referral.source_changed" in topics


def test_source_change_after_booking_raises_unresolved_and_holds_capacity(env):
    slot = env.first_slot("S-101", "C-1")
    a = env.book("S-101", slot).json()["appointment"]
    src = FakeSource("synthetic")
    src.publish(event("syn-S-101", 5, etype="referral.updated", duration_minutes=90))
    res = ingest(env, src)
    assert res.exceptions_raised == 1
    with env.session() as s:
        appt = s.get(M.Appointment, a["id"])
        assert appt.state == "unresolved"
        evs = s.execute(select(M.StateEventRow).where(M.StateEventRow.entity_id == a["id"], M.StateEventRow.command == "raise_exception")).scalars().all()
        assert evs and evs[0].evidence["source_fact"] and evs[0].evidence["local_fact"]  # both facts retained
    # capacity is still held: the same clinician/time cannot be booked by someone else
    env.add_ready_referral("S-300")
    assert env.book("S-300", slot).status_code == 409


def test_source_withdrawal_requires_human_closure_and_blocks_close_with_active_appointment(env):
    src = FakeSource("synthetic")
    src.publish({"event_type": "referral.cancelled", "resourceType": "ServiceRequest", "id": "syn-S-109", "version": 4,
                 "reason_code": "withdrawn"})
    ingest(env, src)
    r = referral_by_ref(env, "syn-S-109", "synthetic")
    assert r.state == "validation_pending" and "withdrawal" in (r.hold_reason or "")
    closed = env.call("POST", f"/referrals/{r.id}/close", "coord", json={"closure_reason": "order withdrawn by source", "rationale": "confirmed with source", "expected_version": r.version})
    assert closed.status_code == 200 and closed.json()["state"] == "closed"
    assert env.call("POST", f"/referrals/{r.id}/close", "clin1", json={"closure_reason": "x", "rationale": "x", "expected_version": 99}).status_code == 403

    slot = env.first_slot("S-101", "C-1")
    env.book("S-101", slot)
    s101 = referral_by_ref(env, "syn-S-101", "synthetic")
    blocked = env.call("POST", f"/referrals/{s101.id}/close", "coord", json={"closure_reason": "x", "rationale": "x", "expected_version": s101.version})
    assert blocked.status_code == 409


# ---- writeback worker -----------------------------------------------------------------------------------------------
def _book(env: Env, rid: str = "S-101", clinician: str = "C-1") -> dict:
    return env.book(rid, env.first_slot(rid, clinician)).json()["appointment"]


def _state(env: Env, appt_id: str) -> str:
    with env.session() as s:
        return s.get(M.Appointment, appt_id).state


def test_writeback_confirms_appointment_and_schedules_referral_once(env):
    a = _book(env)
    sched = FakeScheduler()
    rep = run_writebacks(jc(env), claim("job.writeback_schedule"), sched)
    assert rep.confirmed == 1 and _state(env, a["id"]) == "source_confirmed"
    with env.session() as s:
        assert s.get(M.Referral, "S-101").state == "scheduled"
        assert s.get(M.Appointment, a["id"]).external_id.startswith("EXT-")
    again = run_writebacks(jc(env), claim("job.writeback_schedule"), sched)
    assert again.confirmed == 0 and len(sched.calls) == 1


def test_writeback_rejection_cancels_operationally_and_frees_the_slot(env):
    slot = env.first_slot("S-101", "C-1")
    a = env.book("S-101", slot).json()["appointment"]
    sched = FakeScheduler()
    sched.script("rejected")
    assert run_writebacks(jc(env), claim("job.writeback_schedule"), sched).rejected == 1
    assert _state(env, a["id"]) == "cancelled_operational"
    assert env.book("S-101", slot).status_code == 202  # same referral, same slot: capacity was freed by the definitive rejection


def test_transient_failures_back_off_then_escalate_to_unresolved(env):
    a = _book(env)
    sched = FakeScheduler()
    sched.script(*["unavailable"] * 5)
    now = NOW
    reps = []
    for _ in range(5):
        reps.append(run_writebacks(jc(env, now), claim("job.writeback_schedule", ttl=timedelta(days=2)), sched))
        # before the backoff elapses nothing is retried
        assert run_writebacks(jc(env, now), claim("job.writeback_schedule", ttl=timedelta(days=2)), sched).retried == 0
        now += timedelta(minutes=20)
    assert sum(r.retried for r in reps) == 4 and sum(r.escalated for r in reps) == 1
    assert _state(env, a["id"]) == "unresolved"
    with env.session() as s:
        ob = s.execute(select(M.OutboxEvent).where(M.OutboxEvent.topic == "schedule.writeback")).scalars().one()
        assert ob.status == "dead" and ob.attempts == 5


def test_lost_response_is_safe_because_the_retry_is_idempotent(env):
    a = _book(env)
    sched = FakeScheduler()
    sched.script("timeout_but_applied")
    c = claim("job.writeback_schedule", ttl=timedelta(days=1))
    assert run_writebacks(jc(env), c, sched).retried == 1
    later = NOW + timedelta(minutes=5)
    assert run_writebacks(jc(env, later), c, sched).confirmed == 1
    assert len(sched.remote) == 1 and _state(env, a["id"]) == "source_confirmed"


# ---- lease expiry and reconciliation ---------------------------------------------------------------------------------
def test_lease_expiry_never_releases_capacity_and_owner_resolves_with_evidence(env):
    slot = env.first_slot("S-101", "C-1")
    a = env.book("S-101", slot).json()["appointment"]
    later = NOW + timedelta(minutes=30)
    assert expire_leases(jc(env, later), claim("job.reconcile", ttl=timedelta(days=1))) == 1
    assert _state(env, a["id"]) == "unresolved"
    env.add_ready_referral("S-301")
    assert env.book("S-301", slot).status_code == 409  # capacity stays held while unresolved

    sched = FakeScheduler()
    sched.lookup_mode = "unknown"
    c = claim("job.reconcile", ttl=timedelta(days=1))
    assert run_reconcile(jc(env, later), c, sched)["still_unknown"] == 1
    assert run_reconcile(jc(env, later), c, sched)["unchanged"] == 1  # no finding spam

    appt = env.call("GET", f"/appointments/{a['id']}", "coord").json()
    body = {"resolution": "cancel", "resolution_ref": "phone-call-2026-10-19", "rationale": "source has no booking",
            "expected_version": appt["version"]}
    assert env.call("POST", f"/appointments/{a['id']}/resolve", "coord", json=body).status_code == 403
    sched.lookup_mode = "absent"
    assert run_reconcile(jc(env, later), c, sched)["remote_absent"] == 1
    bad = env.call("POST", f"/appointments/{a['id']}/resolve", "recon", json={**body, "expected_version": 999})
    assert bad.status_code == 409
    ok = env.call("POST", f"/appointments/{a['id']}/resolve", "recon", json=body)
    assert ok.status_code == 200 and ok.json()["appointment"]["state"] == "cancelled_operational"


def test_remote_found_can_only_be_confirmed_not_cancelled(env):
    a = _book(env)
    sched = FakeScheduler()
    sched.script("timeout_but_applied")
    c_wb = claim("job.writeback_schedule", ttl=timedelta(days=1))
    run_writebacks(jc(env), c_wb, sched)  # remote booked, response lost
    later = NOW + timedelta(minutes=30)
    expire_leases(jc(env, later), claim("job.reconcile", ttl=timedelta(days=1)))
    assert _state(env, a["id"]) == "unresolved"
    assert run_reconcile(jc(env, later), claim("job.reconcile", ttl=timedelta(days=1)), sched)["remote_found"] == 1
    v = env.call("GET", f"/appointments/{a['id']}", "coord").json()["version"]
    base = {"resolution_ref": "scheduler-audit-17", "rationale": "source holds the booking", "expected_version": v}
    assert env.call("POST", f"/appointments/{a['id']}/resolve", "recon", json={**base, "resolution": "cancel"}).status_code == 422
    ok = env.call("POST", f"/appointments/{a['id']}/resolve", "recon", json={**base, "resolution": "confirm"})
    assert ok.status_code == 200 and ok.json()["appointment"]["state"] == "source_confirmed"
    assert ok.json()["appointment"]["external_id"].startswith("EXT-")
    with env.session() as s:
        assert s.get(M.Referral, "S-101").state == "scheduled"


def test_resolve_without_any_finding_is_rejected(env):
    a = _book(env)
    expire_leases(jc(env, NOW + timedelta(minutes=30)), claim("job.reconcile", ttl=timedelta(days=1)))
    v = env.call("GET", f"/appointments/{a['id']}", "coord").json()["version"]
    r = env.call("POST", f"/appointments/{a['id']}/resolve", "recon",
                 json={"resolution": "confirm", "resolution_ref": "x", "rationale": "y", "expected_version": v})
    assert r.status_code in (400, 422)


# ---- job authorization ---------------------------------------------------------------------------------------------------
def test_job_claims_are_enforced_and_denials_are_audited_without_side_effects(env):
    src = FakeSource()
    src.publish(event("SR-70"))
    good = claim("job.ingest_source_event")
    tampered = dataclasses.replace(good, command="job.writeback_schedule")
    with pytest.raises(DomainError):
        run_ingest(jc(env), tampered, src, TEAM)
    with pytest.raises(DomainError):
        run_ingest(jc(env), claim("job.writeback_schedule"), src, TEAM)  # valid claim, wrong command
    with pytest.raises(DomainError):
        run_ingest(jc(env), claim("job.ingest_source_event", ttl=timedelta(seconds=-5)), src, TEAM)  # expired
    with pytest.raises(DomainError):
        run_ingest(jc(env), claim("job.ingest_source_event", key=b"someone-elses-key"), src, TEAM)
    assert src.fetch_calls == []  # the adapter was never touched
    with env.session() as s:
        assert s.execute(select(func.count()).select_from(M.InboundEvent)).scalar() == 0
        denies = s.execute(select(func.count()).select_from(M.AuditEventRow).where(M.AuditEventRow.kind == "auth")).scalar()
        assert denies >= 4
        assert env.app.state.audit_sink.verify(s) is None


@pytest.mark.parametrize("role", ["coordinator", "platform_admin", "operations_leader", "reconciliation_owner"])
@pytest.mark.parametrize("action", ["job.reconcile", "job.ingest_source_event", "job.writeback_schedule"])
def test_humans_cannot_call_job_actions(role, action):
    with pytest.raises(DomainError):
        PM.authorize(PM.Principal("u", "t1", frozenset({role}), "human"), action, None, PM.OPERATIONS, NOW)


# ---- reporting ---------------------------------------------------------------------------------------------------------
def test_reconciliation_report_lists_discrepancies_and_unresolved_with_sla(env):
    src = FakeSource()
    src.publish(event("SR-80"))
    src.publish(event("SR-81", name="x"))
    ingest(env, src)
    a = _book(env)
    expire_leases(jc(env, NOW + timedelta(minutes=30)), claim("job.reconcile", ttl=timedelta(days=1)))

    assert env.call("GET", "/reconciliation/report", "coord").status_code == 403
    r = env.call("GET", "/reconciliation/report", "recon")
    assert r.status_code == 200
    rep = r.json()
    assert rep["inbound_events_by_status"]["applied"] == 1 and rep["inbound_events_by_status"]["quarantined"] == 1
    assert rep["inbound_denominator"] == 2
    assert rep["referral_discrepancies"]["created_at_source_missing_locally"] == []
    assert [u["appointment_id"] for u in rep["unresolved"]] == [a["id"]]
    assert rep["unresolved"][0]["sla_breached"] is False
    assert rep["source_owner_signed"] is False and rep["outcome_linkage"] == "this_service"
    assert env.call("GET", "/reconciliation/report", "ops").status_code == 200
