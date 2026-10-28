"""Point-in-time feature rows from analytical-store facts (INT-4).

This module does not open a database and does not import the scheduling service. Callers pass the export of
`analytical_fact`. A record that still carries a rationale, a note, or a column that exists only after the visit is refused.
"""

from __future__ import annotations

from datetime import datetime

import homereach_features as shared

_BANNED = set(shared.FORBIDDEN_AS_FEATURE) | {"rationale", "note", "hold_reason", "evidence"}


def reject_scheduling_rows(facts: list[dict]) -> None:
    for fact in facts:
        keys = set(fact) | set(fact.get("payload") or {})
        found = sorted(keys & _BANNED)
        if found:
            raise ValueError("analytical facts must not carry scheduling or post-outcome fields: " + ", ".join(found))


def vector_at_cutoff(facts: list[dict], *, patient_ref: str, start: datetime, cutoff: datetime, tz: str,
                     travel_minutes: int, reminder_optin: int) -> dict[str, int]:
    """The same vector serving builds. Misses, contacts and travel minutes come from the analytical facts.

    Travel minutes fall back to the supplied integer only when no fact before the cutoff carries them. A fact that
    disagrees with the supplied integer is refused. Reminder opt-in stays supplied: no consent row stores it.
    """
    reject_scheduling_rows(facts)
    stored = shared.travel_minutes_before(facts, patient_ref=patient_ref, cutoff=cutoff)
    if stored is not None and stored != travel_minutes:
        raise ValueError("travel minutes on the analytical facts disagree with the supplied integer")
    return shared.build_vector(
        start=start, cutoff=cutoff, tz=tz,
        prior_missed=shared.prior_missed_before(facts, patient_ref=patient_ref, cutoff=cutoff),
        contacts_before=shared.contacts_before_cutoff(facts, patient_ref=patient_ref, cutoff=cutoff),
        travel_minutes=stored if stored is not None else travel_minutes, reminder_optin=reminder_optin,
    )
