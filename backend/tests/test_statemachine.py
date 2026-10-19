from __future__ import annotations

import pytest

from homereach.domain import roles as R
from homereach.domain.errors import DomainError, ProblemCode
from homereach.domain.machines import ALL_MACHINES, APPOINTMENT, OUTCOME, REFERRAL, RESERVATION
from homereach.domain.statemachine import Ledger

from .conftest import NOW


@pytest.mark.parametrize("machine", ALL_MACHINES.values(), ids=lambda m: m.name)
def test_matrix_is_complete(machine):
    d = machine.describe()
    for name, s in d["states"].items():
        assert s["meaning"] and s["system_of_record"] and s["owner"], name
        if name != machine.initial:
            assert s["legal_predecessors"], f"{machine.name}.{name} unreachable"
    for t in d["transitions"]:
        assert t["audit_event"] and t["actors"]
    for name, spec in machine.states.items():
        if spec.terminal:
            assert not machine.commands_from(name), "terminal states have no outgoing commands"


def test_illegal_transition_has_stable_code():
    with pytest.raises(DomainError) as e:
        REFERRAL.apply("received", "mark_ready", R.COORDINATOR, {})
    assert e.value.code is ProblemCode.ILLEGAL_TRANSITION


def test_requires_evidence_and_actor():
    with pytest.raises(DomainError) as e:
        REFERRAL.apply("validation_pending", "mark_ready", R.COORDINATOR, {"order_verified": True})
    assert e.value.code is ProblemCode.MISSING_EVIDENCE
    ev = {"order_verified": 1, "eligibility_verified": 1, "agreement_recorded": 1}
    with pytest.raises(DomainError) as e2:
        REFERRAL.apply("validation_pending", "mark_ready", R.FIELD_CLINICIAN, ev)
    assert e2.value.code is ProblemCode.ACTOR_NOT_ALLOWED
    assert REFERRAL.apply("validation_pending", "mark_ready", R.COORDINATOR, ev).to_state == "ready"


def test_operations_cannot_clear_clinical_hold():
    ev = {"disposition": "cleared", "reviewer_id": "r1", "evidence_ref": "doc-1"}
    for role in (R.COORDINATOR, R.SCHEDULER, R.OPERATIONS_LEADER, R.SYSTEM):
        with pytest.raises(DomainError) as e:
            REFERRAL.apply("needs_clinical_review", "clinical_clear", role, ev)
        assert e.value.code is ProblemCode.ACTOR_NOT_ALLOWED
    assert REFERRAL.apply("needs_clinical_review", "clinical_clear", R.CLINICAL_REVIEWER, ev).to_state == "ready"


def test_only_clinicians_complete_visits():
    ev = {"encounter_reference": "enc-1", "authenticated_evidence": "sig-1"}
    for role in (R.COORDINATOR, R.SCHEDULER, R.OPERATIONS_LEADER):
        with pytest.raises(DomainError):
            APPOINTMENT.apply("documentation_pending", "complete", role, ev)
    assert APPOINTMENT.apply("documentation_pending", "complete", R.FIELD_CLINICIAN, ev).to_state == "completed"
    with pytest.raises(DomainError) as e:  # completion needs authenticated evidence
        APPOINTMENT.apply("documentation_pending", "complete", R.FIELD_CLINICIAN, {"encounter_reference": "enc-1"})
    assert e.value.code is ProblemCode.MISSING_EVIDENCE


def test_unresolved_is_exception_not_completion():
    t = next(x for x in APPOINTMENT.transitions if x.to_state == "unresolved")
    assert "hold_capacity" in t.side_effects
    assert not any("release" in s or "report_completed_care" in s for s in t.side_effects)
    assert not APPOINTMENT.is_terminal("unresolved")
    ev = {"source_fact": "src:cancelled", "local_fact": "local:confirmed", "resolution_ref": "rec-1"}
    with pytest.raises(DomainError):  # only the reconciliation owner resolves
        APPOINTMENT.apply("unresolved", "resolve", R.COORDINATOR, ev)
    assert APPOINTMENT.apply("unresolved", "resolve", R.RECONCILIATION_OWNER, ev).command == "resolve"
    with pytest.raises(DomainError):  # both facts must be retained
        APPOINTMENT.apply("source_confirmed", "raise_exception", R.SYSTEM, {"source_fact": "x"})


def test_duplicate_and_out_of_order_source_events():
    led = Ledger(RESERVATION)
    led.apply("confirm", R.SYSTEM, NOW, "source ack", {"external_id": "X1", "source_version": 3})
    with pytest.raises(DomainError) as e:  # duplicate confirm
        led.apply("confirm", R.SYSTEM, NOW, "dup", {"external_id": "X1", "source_version": 3})
    assert e.value.code is ProblemCode.ILLEGAL_TRANSITION
    with pytest.raises(DomainError):  # out-of-order: rejection after confirmation
        led.apply("reject", R.SYSTEM, NOW, "late reject", {"reason": "x"})
    assert led.state == "confirmed"


def test_cancellation_while_booking_pending_then_late_confirm_is_illegal():
    led = Ledger(APPOINTMENT)
    led.apply("cancel_operational", R.COORDINATOR, NOW, "clinician unavailable", {"reason": "staffing"})
    with pytest.raises(DomainError):
        led.apply("confirm", R.SYSTEM, NOW, "late remote success", {"external_id": "X", "source_version": 1})
    # the late remote success must be raised as a reconciliation exception by the worker path instead:
    assert led.machine.find("reservation_pending", "raise_exception")


def test_timeout_followed_by_remote_success_goes_through_reconciliation():
    led = Ledger(RESERVATION)
    led.apply("lease_timeout", R.SYSTEM, NOW, "no ack within lease")
    assert led.state == "reconciling"  # NOT auto-confirmed, capacity stays held
    led.apply("remote_found", R.SYSTEM, NOW, "source shows booking", {"external_id": "X9", "source_version": 4})
    assert led.state == "confirmed"


def test_rationale_required_and_amendment_preserves_history():
    led = Ledger(APPOINTMENT)
    with pytest.raises(DomainError):
        led.apply("cancel_patient", R.COORDINATOR, NOW, "  ", {"reason": "x"})
    led.apply("cancel_patient", R.COORDINATOR, NOW, "patient called", {"reason": "pt"})
    first = led.events[0]
    led.amend("cancelled_operational", R.RECONCILIATION_OWNER, NOW, "source shows clinician cancelled", 1, {"evidence_ref": "src-9"})
    assert led.state == "cancelled_operational"
    assert led.events[0] is first and led.events[0].to_state == "cancelled_patient"  # history untouched
    assert led.events[-1].amends == 1
    with pytest.raises(DomainError):  # coordinators cannot amend
        led.amend("completed", R.COORDINATOR, NOW, "x", 1, {"evidence_ref": "e"})


def test_late_documentation_still_completes_from_documentation_pending():
    led = Ledger(APPOINTMENT)
    led.apply("confirm", R.SYSTEM, NOW, "ack", {"external_id": "E", "source_version": 1})
    led.apply("check_in", R.FIELD_CLINICIAN, NOW, "arrived", {"checkin_time": "t", "location_ref": "l"})
    led.apply("check_out", R.FIELD_CLINICIAN, NOW, "left", {"checkout_time": "t2"})
    assert led.state == "documentation_pending"
    led.apply("complete", R.FIELD_CLINICIAN, NOW, "documented 2 days later",
              {"encounter_reference": "enc", "authenticated_evidence": "sig"})
    assert led.state == "completed"


def test_outcome_unknown_is_not_negative():
    assert OUTCOME.initial == "open"
    assert not OUTCOME.is_terminal("open")
    assert OUTCOME.commands_from("open")
