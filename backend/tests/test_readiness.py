from __future__ import annotations

from datetime import timedelta

from homereach.domain.readiness import (
    REQUIRED_KINDS,
    Verification,
    evaluate_readiness,
    queue_order,
    sla_status,
    stale_queue,
)

from .conftest import NOW


def _v(kind, expires=None, effective=None):
    return Verification(kind, NOW - timedelta(days=1), effective or NOW - timedelta(days=1), expires, "src:1", "u1")


def _all(expiry=None):
    return [_v(k, expiry) for k in REQUIRED_KINDS]


def test_ready_when_all_current():
    assert evaluate_readiness(_all(), NOW).ready


def test_missing_evidence_is_hold_not_filled():
    vs = [v for v in _all() if v.kind != "eligibility"]
    r = evaluate_readiness(vs, NOW)
    assert not r.ready and r.missing == ("eligibility",)
    assert "create_hold_or_review_task_for_missing_evidence" in r.actions


def test_expired_order_returns_to_validation_pending():
    vs = [_v("order", NOW - timedelta(hours=1))] + [_v(k) for k in REQUIRED_KINDS if k != "order"]
    r = evaluate_readiness(vs, NOW)
    assert not r.ready and r.expired == ("order",) and "return_to_validation_pending" in r.actions


def test_expiry_before_visit_blocks_ready():
    visit = NOW + timedelta(days=10)
    vs = [_v("eligibility", NOW + timedelta(days=3))] + [_v(k) for k in REQUIRED_KINDS if k != "eligibility"]
    r = evaluate_readiness(vs, NOW, visit_start=visit)
    assert not r.ready and r.expires_before_visit == ("eligibility",)
    assert evaluate_readiness(vs, NOW, visit_start=NOW + timedelta(days=2)).ready


def test_authorization_only_when_required():
    assert evaluate_readiness(_all(), NOW, requires_authorization=False).ready
    r = evaluate_readiness(_all(), NOW, requires_authorization=True)
    assert not r.ready and r.missing == ("authorization",)
    expired = _all() + [_v("authorization", NOW - timedelta(minutes=1))]
    assert evaluate_readiness(expired, NOW, requires_authorization=True).expired == ("authorization",)


def test_not_yet_effective_counts_as_missing():
    vs = [_v("order", effective=NOW + timedelta(days=1))] + [_v(k) for k in REQUIRED_KINDS if k != "order"]
    assert evaluate_readiness(vs, NOW).missing == ("order",)


def test_sla_and_stale_queue():
    s = sla_status("R1", "on_hold", NOW - timedelta(days=8), NOW)
    assert s and s.breached
    fresh = sla_status("R2", "on_hold", NOW - timedelta(days=1), NOW)
    assert fresh and not fresh.breached
    assert sla_status("R3", "completed", NOW, NOW) is None
    stale = stale_queue([("R1", "on_hold", NOW - timedelta(days=9)), ("R2", "on_hold", NOW)], NOW)
    assert [s.referral_id for s in stale] == ["R1"]


def test_queue_order_ignores_model_scores():
    rows = [
        {"id": "a", "service_priority": 2, "received_at": 1, "score": 0.99},
        {"id": "b", "service_priority": 1, "received_at": 5, "score": 0.01},
        {"id": "c", "service_priority": 1, "received_at": 2, "score": 0.5},
    ]
    assert [r["id"] for r in queue_order(rows)] == ["c", "b", "a"]
