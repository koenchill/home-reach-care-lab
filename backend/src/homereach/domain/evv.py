"""Electronic Visit Verification (doc section 7). EVV applies to Medicaid personal care services (PCS) and home health
care services (HHCS) in statutory scope that require an in-home visit. It is NOT a blanket requirement.
The state-approved model, managed-care rules and linkage method must be verified with the state/plan (human gate H0.2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

EVV_SERVICE_CATEGORIES = {"PCS", "HHCS"}
SIX_ELEMENTS = ("service_type", "individual_receiving", "date", "location", "individual_providing", "start_end_time")


def evv_applies(payer_program: str, service_category: str, requires_in_home_visit: bool, state_confirmed: bool) -> bool:
    """Conservative: only when program is Medicaid, category in scope, in-home, AND state/plan scope was confirmed."""
    return (
        payer_program.lower() == "medicaid"
        and service_category in EVV_SERVICE_CATEGORIES
        and requires_in_home_visit
        and state_confirmed
    )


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
