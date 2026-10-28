"""One reconciled outcome per appointment (the outcome state machine).

No row means open. Unknown is not a patient noncompletion and not completed care. The reconciliation owner records
the outcome. A score cannot. The cause and the rationale stay on the state event. The change feed receives only
the command and the states.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from homereach.domain.errors import DomainError, ProblemCode
from homereach.domain.machines import OUTCOME
from homereach.persistence import models as M
from homereach.persistence.services import get_appointment, record_event

RECORD_COMMANDS = (
    "reconcile_completed",
    "reconcile_patient_noncompletion",
    "reconcile_operational_noncompletion",
)


def view(session: Session, tenant: str, appointment_id: str) -> dict[str, Any]:
    """The stored outcome, or open with version 0 when nobody has recorded one. The appointment must exist."""
    get_appointment(session, tenant, appointment_id)
    row = session.get(M.OutcomeRecord, (tenant, appointment_id))
    if row is None:
        return {"appointment_id": appointment_id, "state": OUTCOME.initial, "version": 0}
    return {"appointment_id": appointment_id, "state": row.state, "version": row.version}


def record(
    session: Session,
    tenant: str,
    appointment_id: str,
    command: str,
    role: str,
    actor: str,
    now: datetime,
    rationale: str,
    evidence: dict[str, Any],
    correlation_id: str,
    expected_version: int,
) -> M.OutcomeRecord:
    """Apply one outcome command. `expected_version` 0 is the open outcome that has no row yet."""
    if command not in RECORD_COMMANDS:
        raise DomainError(
            ProblemCode.ILLEGAL_TRANSITION, "that outcome command is not recorded here", {"command": command}
        )
    if not rationale.strip():
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "a rationale is required for every state change")
    get_appointment(session, tenant, appointment_id)
    row = session.get(M.OutcomeRecord, (tenant, appointment_id))
    current = row.version if row is not None else 0
    if expected_version != current:
        raise DomainError(
            ProblemCode.VERSION_CONFLICT, "outcome changed; refresh and review", {"current_version": current}
        )
    state = row.state if row is not None else OUTCOME.initial
    transition = OUTCOME.apply(state, command, role, evidence)
    if row is None:
        row = M.OutcomeRecord(
            tenant_id=tenant,
            appointment_id=appointment_id,
            state=transition.to_state,
            version=1,
            updated_at=now,
        )
        session.add(row)
    else:
        row.state = transition.to_state
        row.version += 1
        row.updated_at = now
    record_event(
        session,
        tenant,
        "outcome",
        appointment_id,
        state,
        transition.to_state,
        command,
        actor,
        now,
        rationale,
        evidence,
        correlation_id,
    )
    session.flush()
    return row
