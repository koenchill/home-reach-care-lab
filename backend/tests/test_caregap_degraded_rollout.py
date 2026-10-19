from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from homereach.domain import caregap as CG
from homereach.domain.degraded import CATALOG, catalog
from homereach.domain.errors import DomainError
from homereach.scoring import rollout as RO

from .apihelp import NOW, Env
from .conftest import utc

M = CG.MEASURES["post_acute_visit_7d"]
T0 = utc(2026, 10, 1, 9)


def facts(ref: str, events=(), excl=frozenset(), trigger=T0) -> CG.PatientFacts:
    return CG.PatientFacts(ref, trigger, tuple(CG.Event(k, at) for k, at in events), excl)


# ---- care-gap measure rules ---------------------------------------------------------------------------------------
def test_gap_statuses_and_window_edges():
    now = T0 + timedelta(days=10)
    cases = {
        "closed": facts("a", [("visit_completed", T0 + timedelta(days=7))]),  # exactly at the boundary counts
        "closed_late": facts("b", [("visit_completed", T0 + timedelta(days=8))]),
        "overdue": facts("c"),
        "excluded": facts("d", excl=frozenset({"hospice_enrolled"})),
    }
    res, _ = CG.evaluate(M, list(cases.values()), now)
    assert {r.patient_ref: r.status for r in res} == {"a": "closed", "b": "closed_late", "c": "overdue", "d": "excluded"}
    assert CG.evaluate_patient(M, facts("e"), T0 + timedelta(days=3)).status == "open"
    assert CG.evaluate_patient(M, facts("f", [("visit_completed", T0 - timedelta(days=1))]), now).status == "overdue"  # before trigger
    assert CG.evaluate_patient(M, facts("g", [("visit_booked", T0 + timedelta(days=1))]), now).status == "overdue"  # not a closing kind


def test_rate_names_its_denominator_and_censors_open_gaps():
    now = T0 + timedelta(days=10)
    roster = [facts("a", [("visit_completed", T0 + timedelta(days=2))]), facts("b"), facts("c"),
              facts("d", excl=frozenset({"patient_withdrew"})), facts("e", trigger=now - timedelta(days=2))]
    _, s = CG.evaluate(M, roster, now)
    assert (s.denominator, s.numerator, s.open, s.overdue, s.excluded) == (3, 1, 1, 2, 1)
    assert s.rate == pytest.approx(1 / 3, abs=1e-4) and "censored" in s.note
    assert CG.evaluate(M, [facts("x", trigger=now)], now)[1].rate is None  # nothing matured: no rate, not 0%


def test_a_score_can_never_close_open_or_exclude_a_gap():
    for kind in ("model_score", "score", "prediction", "risk_score"):
        with pytest.raises(DomainError):
            replace(M, closing_kinds=frozenset({kind}))
        with pytest.raises(DomainError):
            replace(M, exclusion_kinds=frozenset({kind}))
    res = CG.evaluate_patient(M, facts("a", [("model_score", T0 + timedelta(days=1))]), T0 + timedelta(days=10))
    assert res.status == "overdue"
    with pytest.raises(DomainError):
        replace(M, window_days=0)
    assert all(m.status == "draft_needs_owner" for m in CG.MEASURES.values())  # clinical owner must adopt real measures


# ---- degraded modes -----------------------------------------------------------------------------------------------
def test_every_dependency_has_a_complete_degraded_mode():
    deps = {m.dependency for m in CATALOG}
    assert {"source_system", "scheduler", "scoring", "notifications", "primary_database", "identity_provider",
            "evidence_store", "analytics_warehouse"} <= deps
    for m in CATALOG:
        assert m.continues and m.stops and m.never and m.staff_message and m.owner_role and m.recovery_check, m.dependency
    by = {m.dependency: m for m in CATALOG}
    assert any("confirmed" in n for n in by["scheduler"].never)
    assert any("substitute another model" in n for n in by["scoring"].never)
    assert any("shared or local accounts" in n for n in by["identity_provider"].never)
    assert "queue order (it never used scores)" in by["scoring"].continues
    assert len(catalog()) == len(CATALOG)


@pytest.mark.parametrize(("kwargs", "expected"), [
    ({}, "disabled"),
    ({"enable_pilot_prediction": True, "score_display_mode": "shadow"}, "shadow"),
    ({"enable_pilot_prediction": True, "score_display_mode": "display"}, "display"),
])
def test_degraded_modes_endpoint_reports_scoring_state(kwargs, expected):
    from .test_scoring import REG
    e = Env(registry_dir=REG, **kwargs)
    r = e.call("GET", "/system/degraded-modes", "coord")
    assert r.status_code == 200 and r.json()["current"]["scoring"] == expected and len(r.json()["modes"]) == len(CATALOG)
    assert e.call("GET", "/system/degraded-modes", "audit").status_code == 403  # same gate as workspace.read
    if kwargs:
        e.now = NOW + timedelta(days=120)  # model expired
        assert e.call("GET", "/system/degraded-modes", "coord").json()["current"]["scoring"] == "unavailable"


# ---- staged-rollout gates -----------------------------------------------------------------------------------------
READY = RO.GateInputs("shadow", "approved", "APPR-2026-007", 1500, 800, 1.0, "stable", 0, True, True, "SIGNOFF-12")


def test_gate_passes_only_when_every_condition_holds():
    assert RO.evaluate_gate("limited_display", READY).passed
    for change, fragment in [
        ({"approval_status": "synthetic_demo_only"}, "approval"), ({"approval_record_ref": None}, "approval"),
        ({"shadow_scores": 999}, "shadow scores"), ({"prospective_labels": 100}, "labels"),
        ({"calibration_slope": None}, "calibration"), ({"calibration_slope": 0.6}, "calibration"),
        ({"calibration_slope": 1.5}, "calibration"), ({"drift_overall": "action"}, "drift"),
        ({"drift_overall": "unknown"}, "drift"), ({"open_safety_incidents": 1}, "safety"),
        ({"responders_named": False}, "responders"), ({"holdout_configured": False}, "holdout"),
        ({"human_signoff_ref": None}, "sign-off"),
    ]:
        g = RO.evaluate_gate("limited_display", replace(READY, **change))
        assert not g.passed and any(fragment in r for r in g.reasons), (change, g.reasons)


def test_stages_cannot_be_skipped_and_full_display_needs_more_evidence():
    skip = RO.evaluate_gate("full_display", READY)
    assert not skip.passed and any("skipped" in r for r in skip.reasons)
    limited = replace(READY, current_stage="limited_display")
    assert not RO.evaluate_gate("full_display", limited).passed  # 1500 scores / 800 labels is not enough for full display
    assert RO.evaluate_gate("full_display", replace(limited, shadow_scores=6000, prospective_labels=2500)).passed
    assert RO.evaluate_gate("shadow", replace(READY, approval_status="x", drift_overall="action")).passed  # rollback always allowed
    assert not RO.evaluate_gate("nonsense", READY).passed
