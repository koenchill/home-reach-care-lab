"""Change feed, analytical store, evidence versions and closed-loop notices (INT-4, gaps #14 and #39)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import homereach_features as features
import pytest
from sqlalchemy import select

from homereach.integration import cdc, evidence
from homereach.integration.fakes import FakeNotifier, FakeScheduler
from homereach.integration.jobs import run_notices, run_publish, run_writebacks
from homereach.persistence import models as M

from .apihelp import NOW, TENANT, Env
from .test_integration import claim, jc
from .test_metrics import sample


@pytest.fixture()
def env():
    running = Env(metrics_token="metrics-token-for-tests")
    running.init()
    return running


NY = ZoneInfo("America/New_York")
CUTOFF = datetime(2026, 10, 1, 15, tzinfo=NY)
START = datetime(2026, 10, 3, 9, tzinfo=NY)
# The same facts are counted in app/science/tests/test_warehouse.py. A miss or a contact at the cutoff is not included.
FACTS = [
    {"patient_ref": "pt-1", "command": "mark_no_show", "occurred_at": "2026-09-01T15:00:00+00:00", "origin": "state"},
    {"patient_ref": "pt-1", "command": "cancel_patient", "occurred_at": "2026-09-02T15:00:00+00:00", "origin": "state"},
    {"patient_ref": "pt-1", "command": "mark_no_show", "occurred_at": "2026-10-01T19:00:00+00:00", "origin": "state"},
    {"patient_ref": "pt-other", "command": "mark_no_show", "occurred_at": "2026-09-01T15:00:00+00:00", "origin": "state"},
    {"origin": "notice", "patient_ref": "pt-1", "delivery_status": "delivered", "occurred_at": "2026-09-03T15:00:00+00:00"},
    {"origin": "notice", "patient_ref": "pt-1", "delivery_status": "failed", "occurred_at": "2026-09-04T15:00:00+00:00"},
]


def test_misses_and_contacts_match_the_shared_counts():
    assert features.prior_missed_before(FACTS, patient_ref="pt-1", cutoff=CUTOFF) == 2
    assert features.contacts_before_cutoff(FACTS, patient_ref="pt-1", cutoff=CUTOFF) == 1
    vector = features.build_vector(
        start=START, cutoff=CUTOFF, tz="America/New_York", prior_missed=2, contacts_before=1,
        travel_minutes=20, reminder_optin=1,
    )
    assert vector == {"lead_days": 2, "prior_missed": 2, "contacts_before": 1, "travel_minutes": 20, "reminder_optin": 1}


def test_a_rationale_never_reaches_the_feed_and_publish_clears_the_lag(env: Env):
    env.book("S-101", env.first_slot("S-101", "C-1"), key="cdc-book-00001")
    with env.session() as s:
        waiting, _oldest = cdc.unpublished(s, TENANT)
        rows = s.execute(select(M.ChangeFeed)).scalars().all()
        assert waiting >= 1 and rows
        blob = " ".join(str(row.payload) for row in rows)
        assert "Patient selected" not in blob and "rationale" not in blob
        state = s.execute(select(M.StateEventRow).where(M.StateEventRow.machine == "appointment")).scalars().one()
        assert "Patient selected" in state.rationale  # the scheduling record still has it; the feed does not
    text = _metrics(env)
    assert sample(text, "homereach_cdc_unpublished") >= 1
    assert sample(text, "homereach_cdc_lag_seconds") >= 0
    assert run_publish(jc(env), claim("job.publish_analytical")) >= 1
    assert run_publish(jc(env), claim("job.publish_analytical")) == 0  # the same change is not copied twice
    with env.session() as s:
        assert cdc.unpublished(s, TENANT) == (0, None)
        exported = cdc.export_facts(s, TENANT)
    booked = [row for row in exported if row.get("command") == "book"]
    assert booked and all(row.get("patient_ref", "").startswith("pt-") and row.get("travel_minutes") == 20 for row in booked)
    assert all("rationale" not in row and "note" not in row for row in exported)
    assert sample(_metrics(env), "homereach_cdc_unpublished") == 0
    assert sample(_metrics(env), "homereach_cdc_lag_seconds") == 0


def test_writeback_records_versioned_evidence_and_a_notice_is_not_acknowledgement(env: Env):
    booked = env.book("S-101", env.first_slot("S-101", "C-1"), key="cdc-book-00002").json()["appointment"]
    assert run_writebacks(jc(env), claim("job.writeback_schedule"), FakeScheduler()).confirmed == 1
    notifier = FakeNotifier()
    assert run_notices(jc(env), claim("job.send_notice"), notifier)["delivered"] == 1
    assert run_notices(jc(env), claim("job.send_notice"), notifier)["delivered"] == 0
    assert list(notifier.sent) == [f"confirm:{booked['id']}:1"]
    with env.session() as s:
        versions = s.execute(select(M.EvidenceRecord).where(M.EvidenceRecord.subject_id == booked["id"])
                             .order_by(M.EvidenceRecord.version)).scalars().all()
        assert [row.version for row in versions] == [1]
        assert versions[0].prev_hash == ""
        assert versions[0].content_hash == evidence.digest("", versions[0].body, 1)
        assert "rejected by source" not in str(versions[0].body)
        notice = s.get(M.NoticeRow, (TENANT, booked["id"], 1))
        assert notice.kind == "confirmation" and notice.delivery_status == "delivered"
        assert notice.patient_notified_at == NOW and notice.acknowledged_at is None and notice.source_confirmed_at == NOW
    assert run_publish(jc(env), claim("job.publish_analytical")) >= 1
    with env.session() as s:
        exported = cdc.export_facts(s, TENANT)
    assert any(row.get("origin") == "notice" and row.get("delivery_status") == "delivered" for row in exported)
    assert any(row.get("origin") == "evidence" for row in exported)


def test_a_failed_notice_opens_a_manual_task_and_is_not_a_contact(env: Env):
    booked = env.book("S-101", env.first_slot("S-101", "C-1"), key="cdc-book-00003").json()["appointment"]
    run_writebacks(jc(env), claim("job.writeback_schedule"), FakeScheduler())
    notifier = FakeNotifier()
    notifier.script("failed")
    assert run_notices(jc(env), claim("job.send_notice"), notifier)["failed"] == 1
    with env.session() as s:
        notice = s.get(M.NoticeRow, (TENANT, booked["id"], 1))
        assert notice.delivery_status == "failed" and notice.manual_task == "manual_contact:scheduler_queue"
        assert notice.patient_notified_at is None and notice.acknowledged_at is None


def test_evidence_versions_chain(env: Env):
    with env.session() as s:
        first = evidence.put(s, TENANT, "appointment", "apt-chain-1",
                             {"appointment_id": "apt-chain-1", "kind": "writeback_confirmed"}, "worker", NOW)
        second = evidence.put(s, TENANT, "appointment", "apt-chain-1",
                              {"appointment_id": "apt-chain-1", "kind": "remote_found"}, "worker", NOW)
        s.commit()
    assert second.version == 2 and second.prev_hash == first.content_hash
    assert second.content_hash == evidence.digest(first.content_hash, second.body, 2)
    assert first.content_hash != second.content_hash


def _metrics(env: Env) -> str:
    env.app.state.measurements.refresh(force=True)
    return env.client.get("/metrics", headers={"authorization": "Bearer metrics-token-for-tests"}).text
