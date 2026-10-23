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
TENANT_ADMIN = "tenant_admin"  # manages who may use one tenant: suspends and restores access, reviews break-glass, signs off access reviews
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
        TENANT_ADMIN,
    }
)
ALL_ROLES = HUMAN_ROLES | {SYSTEM}

# Synthetic office holders (docs/governance/owner-decisions.md). Subject ids, not real people.
# The privacy official is 45 CFR 164.530(a)(1). The security official is 45 CFR 164.308(a)(2).
# Each person holds one access role. The backup is a different subject, so one absence does not stall dual control.
PRIVACY_OFFICIAL = "priv-1"
PRIVACY_OFFICIAL_BACKUP = "priv-2"
SECURITY_OFFICIAL = "tadm-1"
SECURITY_OFFICIAL_BACKUP = "tadm-2"


def standard_oidc_role_map() -> dict[str, str]:
    """Entra app-role value -> internal role. The value is the role's own name. `system` is absent on purpose."""
    return {role: role for role in sorted(HUMAN_ROLES)}

# Roles that may invoke break-glass (ID-4). Deliberately not the people who review it (privacy officer, tenant admin, auditor),
# not platform admins, and not roles with no clinical or operational need to reach a referral.
BREAK_GLASS_ROLES = frozenset({COORDINATOR, SCHEDULER, CLINICAL_REVIEWER, FIELD_CLINICIAN, ON_CALL_SUPERVISOR, OPERATIONS_LEADER})

# Roles whose holders can see or change more than their own work. A new holder is audited when first seen, and the access review
# report picks them out.
PRIVILEGED_ROLES = frozenset({TENANT_ADMIN, PLATFORM_ADMIN, PRIVACY_OFFICER, AUDITOR, MODEL_APPROVER, RECONCILIATION_OWNER})

# Roles allowed to view a support score (never schedulers; never in lists/queue order).
SCORE_VIEW_ROLES = frozenset({COORDINATOR, CLINICAL_REVIEWER})
