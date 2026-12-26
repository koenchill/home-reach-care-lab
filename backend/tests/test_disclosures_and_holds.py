"""The disclosure log is written when data leaves, a legal hold follows a linked patient, and a purge keeps and removes the right rows."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from homereach.integration.cdc import publish
from homereach.integration.fakes import FakeNotifier, FakeScheduler, FakeSource
from homereach.integration.jobs import run_notices, run_writebacks
from homereach.persistence import models as M
from homereach.retention.purge import RetentionPolicy

from .apihelp import NOW, TENANT, Env
from .test_integration import claim, event, ingest, jc, referral_by_ref
from .test_retention_legal_hold import close_old, hold, purge

ALL = RetentionPolicy({"closed_referral": 30, "outbox_event": 30, "idempotency_receipt": 30})


@pytest.fixture
def env() -> Env:
    e = Env()
    e.init()
    return e


def patient(env: Env, rid: str = "S-101") -> str:
    with env.session() as s:
        return s.get(M.Referral, rid).patient_ref


def log_of(env: Env, ref: str) -> dict:
    r = env.call("GET", f"/patients/{ref}/disclosures", "priv")
    assert r.status_code == 200, r.text
    return r.json()


def book(env: Env, rid: str = "S-101") -> dict:
    r = env.book(rid, env.first_slot(rid, "C-1"))
    assert r.status_code == 202, r.text
    return r.json()["appointment"]


def write(env: Env, scheduler: FakeScheduler, after: timedelta = timedelta(0)):
    return run_writebacks(jc(env, NOW + after), claim("job.writeback_schedule", ttl=timedelta(days=1)), scheduler)


# ---- what is written ---------------------------------------------------------------------------------------------------------
def test_a_booking_a_notice_and_a_cancellation_are_each_logged_once(env):
    a = book(env)
    sched = FakeScheduler()
    sched.script("unavailable")
    write(env, sched)
    write(env, sched, timedelta(minutes=5))  # a retry of the same event is not a second entry
    run_notices(jc(env, NOW + timedelta(minutes=5)), claim("job.send_notice"), FakeNotifier())
    version = env.call("GET", f"/appointments/{a['id']}").json()["version"]
    env.call("POST", f"/appointments/{a['id']}/cancel", json={"category": "patient", "rationale": "called", "expected_version": version},
             headers={"idempotency-key": "disclosure-cancel-1"})
    write(env, sched)
    body = log_of(env, patient(env))
    assert sorted(i["disclosed_to"] for i in body["items"]) == ["notice delivery service", "source scheduler", "source scheduler"]
    assert all(i["by"] for i in body["items"])
    assert any("source scheduler" in line for line in body["recorded"]) and any("audit chain" in line for line in body["not_recorded"])


def test_the_entry_is_committed_before_anything_is_sent(env):
    a = book(env)
    ref = patient(env)

    class Dies(FakeScheduler):
        def writeback(self, idempotency_key, appointment):
            raise ConnectionError("the worker lost its connection after sending")

    with pytest.raises(ConnectionError):
        write(env, Dies())
    seen = log_of(env, ref)["items"]
    assert [i["disclosed_to"] for i in seen] == ["source scheduler"]
    assert env.call("GET", f"/appointments/{a['id']}").json()["state"] == "reservation_pending"


def test_nothing_is_sent_when_the_entry_cannot_be_written(env, monkeypatch):
    book(env)
    sched = FakeScheduler()

    def broken(*_a, **_k):
        raise RuntimeError("the log cannot be written")

    monkeypatch.setattr("homereach.integration.jobs.disclosures.record_once", broken)
    with pytest.raises(RuntimeError):
        write(env, sched)
    assert sched.calls == [] and sched.remote == {}
    monkeypatch.undo()
    assert write(env, sched).confirmed == 1  # the booking was only delayed


def test_nothing_is_logged_for_a_booking_that_is_not_sent(env):
    a = book(env)
    with env.session() as s:
        appt = s.get(M.Appointment, a["id"])
        appt.state, appt.version = "cancelled_operational", appt.version + 1
        s.commit()
    write(env, FakeScheduler())
    assert log_of(env, patient(env))["items"] == []


def test_the_downtime_export_is_logged_for_each_patient_on_it(env):
    book(env)
    env.add_ready_referral("S-300")
    r = env.book("S-300", env.first_slot("S-300", "C-2"))
    assert r.status_code == 202
    listed = env.call("GET", "/export/downtime-schedule", "sched").json()["rows"]
    assert {row["referral_id"] for row in listed} == {"S-101", "S-300"}
    for ref in (patient(env), "pt-S-300"):
        assert [(i["disclosed_to"], i["by"]) for i in log_of(env, ref)["items"]] == [
            ("downtime schedule, printed or saved by staff", "sched-1")]
    assert log_of(env, patient(env, "S-103"))["items"] == []


def test_emergency_access_is_logged_and_ordinary_reading_is_not(env):
    a = book(env)
    env.call("GET", "/referrals/S-101", "coord")
    assert log_of(env, patient(env))["items"] == []
    grant = env.call("POST", "/access/break-glass", "ops", json={
        "reason": "Patient is unreachable and the supervisor needs the referral to coordinate.", "minutes": 30})
    assert grant.status_code == 201
    assert env.call("GET", "/referrals/S-101", "ops").status_code == 200
    assert env.call("GET", f"/appointments/{a['id']}", "ops").status_code == 200
    items = log_of(env, patient(env))["items"]
    assert [(i["disclosed_to"], i["by"]) for i in items] == [("staff member under emergency access", "ops-1")] * 2


# ---- linking two records of one patient ----------------------------------------------------------------------------------------
def test_a_legal_hold_and_the_disclosure_log_follow_a_linked_patient(env):
    src = FakeSource()
    for n, itok in enumerate(("idtok-first-0001", "idtok-second-0002", "idtok-third-0003")):
        src.publish(event(f"SR-5{n}", itok=itok, dtok="demo-shared-0001"))
    ingest(env, src)
    first, second = referral_by_ref(env, "SR-50"), referral_by_ref(env, "SR-51")
    assert hold(env, "patient", second.patient_ref).status_code == 201
    with env.session() as s:
        s.add(M.AccessDisclosureLog(id="dl-old", tenant_id=TENANT, patient_ref=second.patient_ref, disclosed_to="payer", purpose="p", at=NOW, by="w"))
        third = s.execute(select(M.IdentityReview).where(M.IdentityReview.referral_id == referral_by_ref(env, "SR-52").id)).scalars().one()
        third.candidate_patient_ref = second.patient_ref  # it was matched to the record that is about to be linked away
        review = s.execute(select(M.IdentityReview.id).where(M.IdentityReview.referral_id == second.id)).scalar_one()
        s.commit()
    r = env.call("POST", f"/identity-reviews/{review}/decision", json={"decision": "link", "rationale": "same person"})
    assert r.status_code == 200, r.text
    assert [i["disclosed_to"] for i in log_of(env, first.patient_ref)["items"]] == ["payer"]
    close_old(env, second.id)
    rep = purge(env, ALL, dry_run=False)
    assert rep.blocked["legal_hold"] >= 1 and referral_by_ref(env, "SR-51").patient_ref == first.patient_ref  # it used to be deleted
    with env.session() as s:
        assert s.execute(select(M.IdentityReview.candidate_patient_ref).where(
            M.IdentityReview.status == "pending")).scalars().all() == [first.patient_ref]
        audit = s.execute(select(M.AuditEventRow).where(M.AuditEventRow.action == "identity.review", M.AuditEventRow.result == "linked")).scalars().one()
        assert audit.details["legal_holds"] == 1 and audit.details["disclosures"] == 1
        assert first.patient_ref not in str(audit.details) and second.patient_ref not in str(audit.details)
        assert env.app.state.audit_sink.verify(s) is None


# ---- purge ---------------------------------------------------------------------------------------------------------------------
def _with_everything(env: Env, rid: str) -> str:
    """A finished referral with a row in every table that can hold something about it."""
    env.add_ready_referral(rid)
    a = book(env, rid)
    write(env, FakeScheduler())
    run_notices(jc(env), claim("job.send_notice"), FakeNotifier())
    with env.session() as s:
        s.add(M.OutcomeRecord(tenant_id=TENANT, appointment_id=a["id"], state="completed_care", updated_at=NOW))
        s.add(M.OfflineEvent(tenant_id=TENANT, subject="clin-1", client_event_id=f"evt-{rid}", device_id="d", action="visit_note",
                             appointment_id=a["id"], occurred_at=NOW, recorded_at=NOW, note="Gate code changed"))
        s.add(M.SafetyAlertRow(id=f"sa-{rid}", tenant_id=TENANT, appointment_id=a["id"], clinician_id="C-1", planned_end=NOW, raised_at=NOW,
                               primary_role="p", backup_role="b", welfare_check_route="w"))
        s.commit()
        publish(s, TENANT, NOW, limit=1000)
        s.commit()
    return a["id"]


def _left(env: Env, ids: set[str]) -> dict[str, int]:
    """How many rows of each tenant table still name one of the ids, in any column."""
    out = {}
    with env.session() as s:
        for name in M.TENANT_TABLES:
            rows = s.execute(M.Base.metadata.tables[name].select()).all()
            n = sum(any(i in str(v) for i in ids for v in row) for row in rows)
            if n:
                out[name] = n
    return out


@pytest.mark.parametrize("state", ["closed", "completed"])
def test_a_purge_leaves_nothing_about_a_finished_referral_except_the_logs_kept_on_purpose(env, state):
    appt = _with_everything(env, "S-900")
    close_old(env, "S-900")
    with env.session() as s:
        ref = s.get(M.Referral, "S-900")
        ref.state, ref.version = state, ref.version + 1
        s.commit()
    assert {"evidence_record", "notice", "change_feed", "analytical_fact", "offline_event"} <= set(_left(env, {"S-900", appt}))
    rep = purge(env, ALL, dry_run=False, now=NOW + timedelta(days=60))
    assert rep.counts["closed_referral"] == 1
    assert _left(env, {"S-900", appt}) == {"access_disclosure_log": 2}  # it names the patient, whose reference here contains the id


def test_a_hold_also_keeps_the_receipts_and_events_that_name_the_held_visit(env):
    appt = _with_everything(env, "S-900")
    other = _with_everything(env, "S-901")
    assert hold(env, "patient", "pt-S-900").status_code == 201
    later = NOW + timedelta(days=400)
    dry = purge(env, ALL, dry_run=True, now=later)
    done = purge(env, ALL, dry_run=False, now=later)
    assert dry.counts == done.counts and dry.blocked == done.blocked
    left = _left(env, {appt})
    assert left["outbox_event"] == 2 and left["idempotency_receipt"] == 1
    assert done.blocked["legal_hold"] == 3
    assert not {"outbox_event", "idempotency_receipt"} & set(_left(env, {other}))


def test_a_visit_the_source_still_holds_is_not_purged(env):
    appt = _with_everything(env, "S-900")
    close_old(env, "S-900")
    with env.session() as s:
        s.get(M.Appointment, appt).awaiting_source_release = True
        s.commit()
    assert purge(env, ALL, dry_run=False).blocked["active_appointment"] == 1
