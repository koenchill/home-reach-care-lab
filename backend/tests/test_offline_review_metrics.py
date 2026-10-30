from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from homereach.domain import roles as R
from homereach.domain.clinical_review import (
    PatientFacts,
    RepresentativeAuthority,
    assert_can_act,
    dispose,
    open_review,
)
from homereach.domain.errors import DomainError, ProblemCode
from homereach.domain.evv import EvvRecordReference, evv_applies, rule_applies
from homereach.domain.metrics import (
    ReferralFact,
    booking_label,
    conversion,
    coordinator_effort,
    equity_gap,
    time_to_first_visit,
)
from homereach.domain.offline import (
    AuthorizationLease,
    DeviceState,
    QueuedEvent,
    ServerAppointmentView,
    assert_offline_allowed,
    sync_queue,
)

T0 = datetime(2026, 10, 20, 8, tzinfo=UTC)
LEASE = AuthorizationLease("u1", "d1", T0, T0 + timedelta(hours=10), assignment_version=3)


def ev(action="check_in", t=T0 + timedelta(hours=1), cid="e1", user="u1", base=3, payload=None):
    return QueuedEvent(cid, action, "A1", t, user, "d1", payload or {}, base)


def view(state="source_confirmed", assignee="u1", av=3):
    return {"A1": ServerAppointmentView(state, assignee, av, 7)}


NOW = T0 + timedelta(hours=5)


def test_whitelist_only():
    for a in ("check_in", "check_out", "visit_note"):
        assert_offline_allowed(a)
    for a in ("book", "reassign", "referral_review", "change_order", "change_eligibility", "view_score", "complete_visit"):
        with pytest.raises(DomainError) as e:
            assert_offline_allowed(a)
        assert e.value.code is ProblemCode.OFFLINE_ACTION_NOT_ALLOWED


def test_valid_event_is_accepted_unverified_with_original_timestamp():
    r = sync_queue([ev()], view(), LEASE, NOW)[0]
    assert r.status == "accepted_unverified" and r.occurred_at == T0 + timedelta(hours=1)


def test_airplane_mode_cancellation_conflicts_and_server_wins():
    r = sync_queue([ev()], view("cancelled_operational"), LEASE, NOW)[0]
    assert r.status == "conflict" and r.code is ProblemCode.ILLEGAL_TRANSITION


def test_reschedule_and_assignment_change_conflict():
    r = sync_queue([ev()], view(assignee="u2"), LEASE, NOW)[0]
    assert r.status == "conflict" and r.requires_reauth
    r2 = sync_queue([ev()], view(av=4), LEASE, NOW)[0]
    assert r2.code is ProblemCode.VERSION_CONFLICT


def test_role_revocation_rejects_queue():
    r = sync_queue([ev()], view(), LEASE, NOW, revoked_users=frozenset({"u1"}))[0]
    assert r.status == "rejected" and r.code is ProblemCode.AUTHORIZATION_DENIED


def test_expired_lease_event_and_duplicate_replay():
    late = ev(t=T0 + timedelta(hours=11))
    assert sync_queue([late], view(), LEASE, NOW)[0].code is ProblemCode.LEASE_EXPIRED
    dup = sync_queue([ev()], view(), LEASE, NOW, seen_event_ids=frozenset({"e1"}))[0]
    assert dup.status == "accepted" and "duplicate" in dup.detail


def test_disallowed_action_and_long_note_rejected_per_item():
    out = sync_queue([ev("book", cid="a"), ev("visit_note", cid="b", payload={"text": "x" * 500}), ev(cid="c")], view(), LEASE, NOW)
    assert [r.status for r in out] == ["rejected", "rejected", "accepted_unverified"]


def test_concurrent_updates_checkout_before_checkin_conflicts():
    assert sync_queue([ev("check_out")], view("source_confirmed"), LEASE, NOW)[0].status == "conflict"
    assert sync_queue([ev("check_out")], view("checked_in"), LEASE, NOW)[0].status == "accepted_unverified"


def test_banner_shows_stale_and_requires_reauth():
    d = DeviceState(T0, 2, LEASE)
    b = d.banner(T0 + timedelta(hours=1))
    assert b["stale"] and b["queued_events"] == 2 and b["manual_verification_path"] and not b["must_reauthenticate"]
    assert DeviceState(T0, 0, LEASE).banner(T0 + timedelta(hours=11))["must_reauthenticate"]


# ---- clinical review / representatives -----------------------------------------------------------
def test_scores_cannot_create_or_clear_holds():
    with pytest.raises(DomainError):
        open_review("R1", "conflicting_orders", T0, source="model_score")
    with pytest.raises(DomainError):
        open_review("R1", "high_risk_score", T0)
    task = open_review("R1", "conflicting_orders", T0)
    with pytest.raises(DomainError):
        dispose(task, R.CLINICAL_REVIEWER, "r1", "cleared", "ok", "ev1", T0, frozenset({"r1"}), evidence_source="model_score")


def test_only_qualified_clinical_reviewer_disposes():
    task = open_review("R1", "source_contradiction", T0)
    for role in (R.COORDINATOR, R.SCHEDULER, R.OPERATIONS_LEADER):
        with pytest.raises(DomainError) as e:
            dispose(task, role, "x", "cleared", "ok", "ev", T0, frozenset({"x"}))
        assert e.value.code is ProblemCode.CLINICAL_HOLD_ACTIVE
    with pytest.raises(DomainError):
        dispose(task, R.CLINICAL_REVIEWER, "unqualified", "cleared", "ok", "ev", T0, frozenset({"r1"}))
    assert task.overdue(T0 + timedelta(hours=25)) and not task.overdue(T0 + timedelta(hours=1))
    dispose(task, R.CLINICAL_REVIEWER, "r1", "cleared", "contradiction resolved", "ev1", T0, frozenset({"r1"}))
    assert task.disposition == "cleared" and not task.overdue(T0 + timedelta(days=9))


def test_representative_authority_expired_revoked_disputed_block_actions():
    ok = RepresentativeAuthority("valid", frozenset({"agree_to_service"}), "poa-doc", "v1", T0 - timedelta(days=1), T0 + timedelta(days=30))
    assert_can_act(ok, "agree_to_service", T0)
    for bad in (
        RepresentativeAuthority("revoked", ok.permitted_scopes, "x", "v", T0 - timedelta(days=1)),
        RepresentativeAuthority("disputed", ok.permitted_scopes, "x", "v", T0 - timedelta(days=1)),
        RepresentativeAuthority("valid", ok.permitted_scopes, "x", "v", T0 - timedelta(days=9), T0 - timedelta(days=1)),
    ):
        with pytest.raises(DomainError) as e:
            assert_can_act(bad, "agree_to_service", T0)
        assert e.value.code is ProblemCode.AUTHORITY_INVALID
    with pytest.raises(DomainError):
        assert_can_act(ok, "receive_contact", T0)  # scope not covered
    with pytest.raises(DomainError):
        assert_can_act(None, "agree_to_service", T0)
    f = PatientFacts(True, False, True, False)  # facts are independent
    assert f.preference_recorded and not f.permission_to_contact


# ---- evv ----------------------------------------------------------------------------------------
def test_evv_is_not_blanket():
    assert rule_applies("Medicaid", "PCS", True, True)
    assert not rule_applies("Medicaid", "PCS", True, False)  # state scope unconfirmed
    assert not rule_applies("commercial", "PCS", True, True)
    assert not rule_applies("Medicaid", "telehealth", True, True)
    assert evv_applies("Medicaid", "PCS", True, True) is False  # a caller cannot switch it on
    rec = EvvRecordReference("A1", None, {"service_type": "PCS", "date": "2026-10-20"})
    assert not rec.complete and "location" in rec.missing_elements()


# ---- metrics ------------------------------------------------------------------------------------
N0 = datetime(2026, 10, 19, tzinfo=UTC)


def fact(i, days_ago, done_after=None, withdrawn=False, group=None, touches=1):
    elig = N0 - timedelta(days=days_ago)
    return ReferralFact(f"R{i}", elig, withdrawn, elig + timedelta(days=done_after) if done_after is not None else None, group, touches)


def test_conversion_excludes_withdrawn_and_reports_censored_separately():
    facts = [fact(1, 60, 10), fact(2, 60, None), fact(3, 60, 45), fact(4, 60, 5, withdrawn=True), fact(5, 5, None), fact(6, 5, 2)]
    c = conversion(facts, 30, N0)
    assert (c.numerator, c.denominator, c.censored) == (1, 3, 2)
    assert c.rate == pytest.approx(1 / 3)


def test_time_to_visit_median_p90_and_censored():
    facts = [fact(i, 90, d) for i, d in enumerate([2, 4, 6, 8, 10, 12, 14, 16, 18, 20])] + [fact(99, 5, None)]
    t = time_to_first_visit(facts, 30, N0)
    assert (t.n_completed, t.median_days, t.p90_days, t.censored) == (10, 10, 18, 1)


def test_equity_gap_suppresses_small_groups():
    facts = [fact(i, 60, 5 if i % 2 else None, group="A") for i in range(40)] + [fact(100 + i, 60, 5, group="B") for i in range(5)]
    gaps = {g.subgroup: g for g in equity_gap(facts, 30, N0, min_n=30)}
    assert not gaps["A"].suppressed and gaps["B"].suppressed and gaps["B"].gap_vs_overall is None


def test_effort_undefined_when_no_visits():
    assert coordinator_effort(10, 0) is None and coordinator_effort(10, 4) == 2.5


def test_booking_label_patient_side_only_and_unknown_not_negative():
    assert booking_label("cancelled_patient", True, True) == 1
    assert booking_label("no_show", True, True) == 1
    assert booking_label("completed", True, True) == 0
    for operational in ("cancelled_provider", "cancelled_operational", "service_incomplete"):
        assert booking_label(operational, True, True) is None  # never a positive patient label
    assert booking_label("completed", True, False) is None  # immature label = unknown
    assert booking_label(None, True, True) is None
    assert booking_label("no_show", False, True) is None
