"""Electronic Visit Verification (doc section 7). EVV applies to Medicaid personal care services (PCS) and home health
care services (HHCS) in statutory scope that require an in-home visit. It is NOT a blanket requirement.
The state-approved model, managed-care rules and linkage method must be verified with the state/plan (human gate H0.2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

EVV_SERVICE_CATEGORIES = {"PCS", "HHCS"}
SIX_ELEMENTS = (
    "service_type",
    "individual_receiving",
    "date",
    "location",
    "individual_providing",
    "start_end_time",
)


def rule_applies(
    payer_program: str, service_category: str, requires_in_home_visit: bool, state_confirmed: bool
) -> bool:
    """Statutory shape only. A true result is not a submission and does not record a state confirmation."""
    return (
        payer_program.lower() == "medicaid"
        and service_category in EVV_SERVICE_CATEGORIES
        and requires_in_home_visit
        and state_confirmed
    )


def evv_applies(
    payer_program: str, service_category: str, requires_in_home_visit: bool, state_confirmed: bool
) -> bool:
    """H0.2 has not recorded a confirmation. A caller-supplied true does not switch this on."""
    if not state_confirmation_recorded():
        return False
    return rule_applies(payer_program, service_category, requires_in_home_visit, state_confirmed)


@dataclass(frozen=True)
class EvvRecordReference:
    appointment_id: str
    aggregator_ref: str | None
    elements: dict[str, str]
    submitted_at: datetime | None = None

    def missing_elements(self) -> list[str]:
        return [e for e in SIX_ELEMENTS if not self.elements.get(e)]

    @property
    def complete(self) -> bool:
        return not self.missing_elements()


def state_confirmation_recorded() -> bool:
    """H0.2 is open. This service does not store a state or plan confirmation."""
    return False


def submission_allowed(
    record: EvvRecordReference,
    payer_program: str,
    service_category: str,
    requires_in_home_visit: bool,
) -> bool:
    """A visit is not sent to an aggregator. Confirmation is not recorded, so this stays false."""
    if not state_confirmation_recorded():
        return False
    return evv_applies(payer_program, service_category, requires_in_home_visit, True) and record.complete
