"""Analytical facts are the only input to a training row. The scheduling database is not imported here."""

from __future__ import annotations

import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import homereach_features as features
import pytest

from homereach_science.warehouse import reject_scheduling_rows, vector_at_cutoff

NY = ZoneInfo("America/New_York")
CUTOFF = datetime(2026, 10, 1, 15, tzinfo=NY)
START = datetime(2026, 10, 3, 9, tzinfo=NY)
# Same fixture as backend/tests/test_cdc.py.
FACTS = [
    {"patient_ref": "pt-1", "command": "mark_no_show", "occurred_at": "2026-09-01T15:00:00+00:00", "origin": "state"},
    {"patient_ref": "pt-1", "command": "cancel_patient", "occurred_at": "2026-09-02T15:00:00+00:00", "origin": "state"},
    {"patient_ref": "pt-1", "command": "mark_no_show", "occurred_at": "2026-10-01T19:00:00+00:00", "origin": "state"},
    {"patient_ref": "pt-other", "command": "mark_no_show", "occurred_at": "2026-09-01T15:00:00+00:00", "origin": "state"},
    {"origin": "notice", "patient_ref": "pt-1", "delivery_status": "delivered", "occurred_at": "2026-09-03T15:00:00+00:00"},
    {"origin": "notice", "patient_ref": "pt-1", "delivery_status": "failed", "occurred_at": "2026-09-04T15:00:00+00:00"},
]


def test_the_warehouse_module_does_not_open_the_scheduling_database():
    assert "homereach.persistence" not in sys.modules
    assert "homereach.persistence.models" not in sys.modules


def test_counts_match_the_shared_library_and_a_note_is_refused():
    assert features.prior_missed_before(FACTS, patient_ref="pt-1", cutoff=CUTOFF) == 2
    assert features.contacts_before_cutoff(FACTS, patient_ref="pt-1", cutoff=CUTOFF) == 1
    vector = vector_at_cutoff(
        FACTS, patient_ref="pt-1", start=START, cutoff=CUTOFF, tz="America/New_York",
        travel_minutes=20, reminder_optin=1,
    )
    assert vector == {"lead_days": 2, "prior_missed": 2, "contacts_before": 1, "travel_minutes": 20, "reminder_optin": 1}
    recorded = [*FACTS, {"patient_ref": "pt-1", "travel_minutes": 30, "occurred_at": "2026-09-05T15:00:00+00:00"}]
    used = vector_at_cutoff(
        recorded, patient_ref="pt-1", start=START, cutoff=CUTOFF, tz="America/New_York",
        travel_minutes=30, reminder_optin=1,
    )
    assert used["travel_minutes"] == 30
    with pytest.raises(ValueError, match="disagree"):
        vector_at_cutoff(
            recorded, patient_ref="pt-1", start=START, cutoff=CUTOFF, tz="America/New_York",
            travel_minutes=20, reminder_optin=1,
        )
    with pytest.raises(ValueError, match="rationale"):
        reject_scheduling_rows([{"rationale": "free text", "patient_ref": "pt-1"}])
    with pytest.raises(ValueError, match="outcome_cause"):
        vector_at_cutoff([{**FACTS[0], "outcome_cause": "no_show"}], patient_ref="pt-1", start=START, cutoff=CUTOFF,
                         tz="America/New_York", travel_minutes=20, reminder_optin=1)
