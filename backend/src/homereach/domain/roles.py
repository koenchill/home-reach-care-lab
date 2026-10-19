"""Role vocabulary shared by state machines, the authorization matrix and the API."""

from __future__ import annotations

COORDINATOR = "coordinator"
SCHEDULER = "scheduler"
CLINICAL_REVIEWER = "clinical_reviewer"
FIELD_CLINICIAN = "field_clinician"
APPLIED_SCIENTIST = "applied_scientist"
OPERATIONS_LEADER = "operations_leader"
AUDITOR = "auditor"
PRIVACY_OFFICER = "privacy_officer"
RECONCILIATION_OWNER = "reconciliation_owner"
ON_CALL_SUPERVISOR = "on_call_supervisor"
MODEL_APPROVER = "model_approver"
PLATFORM_ADMIN = "platform_admin"
SYSTEM = "system"  # workers / machine identities

HUMAN_ROLES = frozenset(
    {
        COORDINATOR,
        SCHEDULER,
        CLINICAL_REVIEWER,
        FIELD_CLINICIAN,
        APPLIED_SCIENTIST,
        OPERATIONS_LEADER,
        AUDITOR,
        PRIVACY_OFFICER,
        RECONCILIATION_OWNER,
        ON_CALL_SUPERVISOR,
        MODEL_APPROVER,
        PLATFORM_ADMIN,
    }
)
ALL_ROLES = HUMAN_ROLES | {SYSTEM}

# Roles allowed to view a support score (never schedulers; never in lists/queue order).
SCORE_VIEW_ROLES = frozenset({COORDINATOR, CLINICAL_REVIEWER})
