"""Concrete transition matrices (version 1) for Referral, ScheduleProposal, Reservation, Appointment, Outcome.

Design rules from the source document:
* Local reservation-pending, source-confirmed, checked-in, documentation-pending and completed-with-
  authenticated-evidence are distinct states.
* `unresolved` is a reconciliation exception, not a completion state: both source and local facts are
  retained, a named owner/SLA exists, and capacity is NOT released and no completed care is reported.
* Only clinicians complete visits. Operations staff manage logistics, not clinical outcomes.
* Operations roles cannot clear clinical holds; scores cannot clear or create them.
"""

from __future__ import annotations

from . import roles as R
from .statemachine import StateMachine, StateSpec, Transition

_ANY_STAFF = frozenset({R.COORDINATOR, R.SCHEDULER})
_SYS = frozenset({R.SYSTEM})

# ---------------------------------------------------------------------------------------------
REFERRAL = StateMachine(
    name="referral",
    version="1",
    initial="received",
    states=[
        StateSpec("received", "Referral ingested from the authoritative source", "source", "intake"),
        StateSpec("validation_pending", "Awaiting verification of order, eligibility and agreement", "homereach", "coordinator"),
        StateSpec("ready", "All required verifications current; eligible for scheduling", "homereach", "coordinator"),
        StateSpec("needs_clinical_review", "Non-diagnostic clinical-review trigger fired", "homereach", "clinical_reviewer"),
        StateSpec("on_hold", "Held with a documented reason", "homereach", "coordinator"),
        StateSpec("scheduled", "An appointment is source-confirmed", "source", "scheduler"),
        StateSpec("completed", "Visit completed with authenticated documentation", "source", "clinical_reviewer", terminal=True),
        StateSpec("closed", "Patient decline, withdrawn order or other documented closure", "homereach", "coordinator", terminal=True),
    ],
    transitions=[
        Transition("received", "validation_pending", "begin_validation", _ANY_STAFF | _SYS, (), ("create_validation_task",), "referral.validation_started"),
        Transition("validation_pending", "ready", "mark_ready", _ANY_STAFF, ("order_verified", "eligibility_verified", "agreement_recorded"), (), "referral.ready"),
        Transition("validation_pending", "needs_clinical_review", "flag_clinical_review", _ANY_STAFF | _SYS | {R.CLINICAL_REVIEWER}, ("trigger",), ("create_review_task",), "referral.review_flagged"),
        Transition("validation_pending", "on_hold", "place_hold", _ANY_STAFF | {R.CLINICAL_REVIEWER}, ("hold_reason",), ("create_hold_task",), "referral.hold_placed", 14 * 86400),
        Transition("ready", "validation_pending", "expire_inputs", _SYS, ("expired_input",), ("create_validation_task",), "referral.inputs_expired"),
        Transition("ready", "on_hold", "place_hold", _ANY_STAFF | {R.CLINICAL_REVIEWER}, ("hold_reason",), ("create_hold_task",), "referral.hold_placed", 14 * 86400),
        Transition("ready", "needs_clinical_review", "flag_clinical_review", _ANY_STAFF | _SYS | {R.CLINICAL_REVIEWER}, ("trigger",), ("create_review_task",), "referral.review_flagged"),
        Transition("ready", "scheduled", "schedule", _ANY_STAFF | _SYS, ("appointment_id",), ("release_proposal",), "referral.scheduled"),
        Transition("needs_clinical_review", "ready", "clinical_clear", frozenset({R.CLINICAL_REVIEWER}), ("disposition", "reviewer_id", "evidence_ref"), (), "referral.review_cleared"),
        Transition("needs_clinical_review", "on_hold", "place_hold", frozenset({R.CLINICAL_REVIEWER}), ("hold_reason",), ("create_hold_task",), "referral.hold_placed", 14 * 86400),
        Transition("on_hold", "validation_pending", "resume", _ANY_STAFF | {R.CLINICAL_REVIEWER}, ("resume_reason",), ("create_validation_task",), "referral.hold_resumed"),
        Transition("scheduled", "ready", "reopen_after_cancellation", _ANY_STAFF | _SYS, ("cancellation_category",), ("release_capacity_after_reconciliation",), "referral.reopened"),
        Transition("scheduled", "ready", "reopen_after_missed_visit", _SYS, ("visit_outcome",), (), "referral.reopened"),
        Transition("scheduled", "completed", "record_completion", frozenset({R.FIELD_CLINICIAN, R.CLINICAL_REVIEWER}), ("encounter_reference", "authenticated_evidence"), ("report_completed_care",), "referral.completed"),
        *[
            Transition(s, "closed", "close", _ANY_STAFF, ("closure_reason",), ("release_capacity_after_reconciliation",), "referral.closed")
            for s in ("received", "validation_pending", "ready", "on_hold", "scheduled", "needs_clinical_review")
        ],
    ],
)

# ---------------------------------------------------------------------------------------------
SCHEDULE_PROPOSAL = StateMachine(
    name="schedule_proposal",
    version="1",
    initial="proposed",
    states=[
        StateSpec("proposed", "A feasible slot proposal; NOT a reservation", "homereach", "scheduler"),
        StateSpec("accepted", "Reviewed proposal accepted; booking intent created", "homereach", "scheduler", terminal=True),
        StateSpec("rejected", "Rejected by reviewer", "homereach", "scheduler", terminal=True),
        StateSpec("superseded", "Invalidated by a version change (referral/source/capacity)", "homereach", "system", terminal=True),
        StateSpec("expired", "Proposal lifetime elapsed", "homereach", "system", terminal=True),
    ],
    transitions=[
        Transition("proposed", "accepted", "accept", _ANY_STAFF, ("expected_source_version", "idempotency_key"), ("create_booking_intent", "write_outbox"), "proposal.accepted", 900),
        Transition("proposed", "rejected", "reject", _ANY_STAFF, (), (), "proposal.rejected"),
        Transition("proposed", "superseded", "supersede", _SYS, ("new_version",), (), "proposal.superseded"),
        Transition("proposed", "expired", "expire", _SYS, (), (), "proposal.expired"),
    ],
)

# ---------------------------------------------------------------------------------------------
RESERVATION = StateMachine(
    name="reservation",
    version="1",
    initial="pending",
    states=[
        StateSpec("pending", "Local capacity held under a lease; external reservation not yet acknowledged", "homereach", "scheduler"),
        StateSpec("confirmed", "Authoritative scheduler acknowledged and returned an external id", "source", "scheduler"),
        StateSpec("rejected", "Authoritative scheduler rejected the booking", "source", "scheduler", terminal=True),
        StateSpec("reconciling", "Lease/timeout elapsed; remote outcome unknown; capacity stays held", "homereach", "reconciliation_owner"),
        StateSpec("released", "Capacity released idempotently after source reconciliation", "homereach", "scheduler", terminal=True),
    ],
    transitions=[
        Transition("pending", "confirmed", "confirm", _SYS, ("external_id", "source_version"), ("notify_patient_intent",), "reservation.confirmed"),
        Transition("pending", "rejected", "reject", _SYS, ("reason",), ("release_capacity",), "reservation.rejected"),
        Transition("pending", "reconciling", "lease_timeout", _SYS, (), ("create_reconciliation_task",), "reservation.reconciling", 3600),
        Transition("reconciling", "confirmed", "remote_found", _SYS | {R.RECONCILIATION_OWNER}, ("external_id", "source_version"), (), "reservation.confirmed_after_reconciliation"),
        Transition("reconciling", "released", "remote_absent", _SYS | {R.RECONCILIATION_OWNER}, ("source_check_ref",), ("release_capacity",), "reservation.released_after_reconciliation"),
        Transition("confirmed", "released", "cancel_after_reconciliation", _SYS | {R.RECONCILIATION_OWNER}, ("source_cancellation_ref",), ("release_capacity",), "reservation.released"),
    ],
)

# ---------------------------------------------------------------------------------------------
_CANCEL_STATES = ("cancelled_patient", "cancelled_operational", "cancelled_provider")
_APPOINTMENT_TERMINALS = ("completed", "no_show", "service_incomplete", "rescheduled", *_CANCEL_STATES)

APPOINTMENT = StateMachine(
    name="appointment",
    version="1",
    initial="reservation_pending",
    states=[
        StateSpec("reservation_pending", "Local reservation pending source confirmation (shown as 'reserved')", "homereach", "scheduler"),
        StateSpec("source_confirmed", "Authoritative scheduler confirmed (shown as 'confirmed')", "source", "scheduler"),
        StateSpec("checked_in", "Clinician checked in on arrival (safety + EVV link where applicable)", "homereach", "field_clinician"),
        StateSpec("documentation_pending", "Clinician checked out; encounter documentation not yet authenticated", "homereach", "field_clinician"),
        StateSpec("completed", "Completed with authenticated encounter evidence", "source", "clinical_reviewer", terminal=True),
        StateSpec("service_incomplete", "Visit occurred but service not completed", "source", "clinical_reviewer", terminal=True),
        StateSpec("no_show", "Patient not present", "source", "scheduler", terminal=True),
        StateSpec("rescheduled", "Replaced by a new appointment", "source", "scheduler", terminal=True),
        StateSpec("cancelled_patient", "Patient-initiated cancellation", "source", "scheduler", terminal=True),
        StateSpec("cancelled_operational", "Operational cancellation (not a patient attribute)", "source", "scheduler", terminal=True),
        StateSpec("cancelled_provider", "Provider/staffing cancellation (not a patient attribute)", "source", "scheduler", terminal=True),
        StateSpec("unresolved", "Reconciliation exception: source and local facts conflict; retained, owned, SLA-bound", "homereach", "reconciliation_owner"),
    ],
    transitions=[
        Transition("reservation_pending", "source_confirmed", "confirm", _SYS, ("external_id", "source_version"), ("notify_patient_intent",), "appointment.source_confirmed"),
        Transition("reservation_pending", "cancelled_operational", "cancel_operational", _ANY_STAFF | _SYS, ("reason",), ("release_capacity_after_reconciliation",), "appointment.cancelled_operational"),
        Transition("reservation_pending", "cancelled_patient", "cancel_patient", _ANY_STAFF, ("reason",), ("release_capacity_after_reconciliation",), "appointment.cancelled_patient"),
        Transition("source_confirmed", "checked_in", "check_in", frozenset({R.FIELD_CLINICIAN}), ("checkin_time", "location_ref"), ("start_safety_timer", "link_evv"), "appointment.checked_in"),
        Transition("source_confirmed", "cancelled_patient", "cancel_patient", _ANY_STAFF, ("reason",), ("release_capacity_after_reconciliation", "notify_change"), "appointment.cancelled_patient"),
        Transition("source_confirmed", "cancelled_operational", "cancel_operational", _ANY_STAFF, ("reason",), ("release_capacity_after_reconciliation", "notify_change"), "appointment.cancelled_operational"),
        Transition("source_confirmed", "cancelled_provider", "cancel_provider", _ANY_STAFF | {R.FIELD_CLINICIAN}, ("reason",), ("release_capacity_after_reconciliation", "notify_change"), "appointment.cancelled_provider"),
        Transition("source_confirmed", "rescheduled", "reschedule", _ANY_STAFF, ("new_appointment_id",), ("notify_change",), "appointment.rescheduled"),
        Transition("source_confirmed", "no_show", "mark_no_show", frozenset({R.FIELD_CLINICIAN, R.SCHEDULER}), ("attempt_log",), (), "appointment.no_show"),
        Transition("checked_in", "documentation_pending", "check_out", frozenset({R.FIELD_CLINICIAN}), ("checkout_time",), ("stop_safety_timer",), "appointment.checked_out"),
        Transition("checked_in", "service_incomplete", "mark_service_incomplete", frozenset({R.FIELD_CLINICIAN}), ("reason", "checkout_time"), ("stop_safety_timer",), "appointment.service_incomplete"),
        Transition("documentation_pending", "completed", "complete", frozenset({R.FIELD_CLINICIAN, R.CLINICAL_REVIEWER}), ("encounter_reference", "authenticated_evidence"), ("report_completed_care",), "appointment.completed", 3 * 86400),
        Transition("documentation_pending", "service_incomplete", "mark_service_incomplete", frozenset({R.FIELD_CLINICIAN, R.CLINICAL_REVIEWER}), ("reason",), (), "appointment.service_incomplete"),
        *[
            Transition(s, "unresolved", "raise_exception", _SYS | {R.RECONCILIATION_OWNER}, ("source_fact", "local_fact"), ("create_reconciliation_task", "hold_capacity"), "appointment.unresolved", 2 * 86400)
            for s in ("reservation_pending", "source_confirmed", "checked_in", "documentation_pending")
        ],
        *[
            Transition("unresolved", s, "resolve", frozenset({R.RECONCILIATION_OWNER}), ("source_fact", "local_fact", "resolution_ref"), (), "appointment.resolved")
            for s in ("source_confirmed", "checked_in", "documentation_pending", *_APPOINTMENT_TERMINALS)
        ],
        # The exception stays open and owned; the clinician can still say they have left. Only with an open check-in (persistence.services).
        Transition("unresolved", "unresolved", "check_out", frozenset({R.FIELD_CLINICIAN}), ("checkout_time",), ("stop_safety_timer",), "appointment.checked_out"),
    ],
)

# ---------------------------------------------------------------------------------------------
OUTCOME = StateMachine(
    name="outcome",
    version="1",
    initial="open",
    states=[
        StateSpec("open", "No reconciled outcome yet; unknown is not negative", "homereach", "reconciliation_owner"),
        StateSpec("completed_care", "Source-reconciled completed care with documentation", "source", "clinical_reviewer", terminal=True),
        StateSpec("not_completed_patient", "Patient-side noncompletion (positive label class)", "source", "reconciliation_owner", terminal=True),
        StateSpec("not_completed_operational", "Provider/operational noncompletion (separate operations label)", "source", "reconciliation_owner", terminal=True),
        StateSpec("unresolved", "Reconciliation exception; excluded from completed-care reporting", "homereach", "reconciliation_owner"),
    ],
    transitions=[
        Transition("open", "completed_care", "reconcile_completed", _SYS | {R.RECONCILIATION_OWNER}, ("encounter_reference", "authenticated_evidence"), (), "outcome.completed"),
        Transition("open", "not_completed_patient", "reconcile_patient_noncompletion", _SYS | {R.RECONCILIATION_OWNER}, ("source_ref", "cause"), (), "outcome.patient_noncompletion"),
        Transition("open", "not_completed_operational", "reconcile_operational_noncompletion", _SYS | {R.RECONCILIATION_OWNER}, ("source_ref", "cause"), (), "outcome.operational_noncompletion"),
        Transition("open", "unresolved", "raise_exception", _SYS, ("source_fact", "local_fact"), ("create_reconciliation_task",), "outcome.unresolved", 2 * 86400),
        Transition("unresolved", "completed_care", "resolve_completed", frozenset({R.RECONCILIATION_OWNER}), ("encounter_reference", "authenticated_evidence", "resolution_ref"), (), "outcome.resolved"),
        Transition("unresolved", "not_completed_patient", "resolve_patient", frozenset({R.RECONCILIATION_OWNER}), ("source_ref", "cause", "resolution_ref"), (), "outcome.resolved"),
        Transition("unresolved", "not_completed_operational", "resolve_operational", frozenset({R.RECONCILIATION_OWNER}), ("source_ref", "cause", "resolution_ref"), (), "outcome.resolved"),
    ],
)

ALL_MACHINES: dict[str, StateMachine] = {
    m.name: m for m in (REFERRAL, SCHEDULE_PROPOSAL, RESERVATION, APPOINTMENT, OUTCOME)
}

# Patient-side label definition (appendix gap #3): only these are the positive class.
PATIENT_SIDE_NONCOMPLETION = frozenset({"cancelled_patient", "no_show"})
OPERATIONAL_NONCOMPLETION = frozenset({"cancelled_operational", "cancelled_provider", "service_incomplete"})
