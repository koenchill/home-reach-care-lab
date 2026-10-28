from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

import homereach_features as F

NY = "America/New_York"
GOOD = {"lead_days": 5, "prior_missed": 1, "contacts_before": 2, "travel_minutes": 20, "reminder_optin": 1}


def test_contract_is_what_the_model_documentation_says():
    assert F.FEATURES == ("lead_days", "prior_missed", "contacts_before", "travel_minutes", "reminder_optin")
    assert set(F.BOUNDS) == set(F.FEATURES)
    assert not set(F.FEATURES) & (set(F.AUDIT_ONLY) | set(F.FORBIDDEN_AS_FEATURE))
    assert F.contract()["version"] == F.FEATURE_VERSION


def test_fingerprint_changes_with_any_part_of_the_contract(monkeypatch):
    base = F.contract_fingerprint()
    assert base == F.contract_fingerprint()
    monkeypatch.setattr(F, "BOUNDS", {**F.BOUNDS, "lead_days": (0, 31)})
    assert F.contract_fingerprint() != base
    monkeypatch.undo()
    monkeypatch.setattr(F, "FEATURES", tuple(reversed(F.FEATURES)))
    assert F.contract_fingerprint() != base
    monkeypatch.undo()
    monkeypatch.setattr(F, "FEATURE_VERSION", "booking-features-v2")
    assert F.contract_fingerprint() != base


@pytest.mark.parametrize("change, code", [
    ({"lead_days": 5.5}, "integer"), ({"lead_days": float("nan")}, "integer"), ({"lead_days": float("inf")}, "integer"),
    ({"travel_minutes": True}, "integer"), ({"travel_minutes": "20"}, "integer"), ({"travel_minutes": None}, "integer"),
    ({"lead_days": 31}, "range"), ({"lead_days": -1}, "range"), ({"reminder_optin": 2}, "range"), ({"travel_minutes": 2}, "range"),
])
def test_validation_refuses_bad_values(change, code):
    with pytest.raises(F.FeatureError) as e:
        F.validate_vector({**GOOD, **change})
    assert e.value.code == code and isinstance(e.value, ValueError)


def test_validation_refuses_missing_and_extra_names():
    with pytest.raises(F.FeatureError) as e:
        F.validate_vector({k: v for k, v in GOOD.items() if k != "lead_days"})
    assert e.value.code == "contract" and e.value.details["missing"] == ["lead_days"]
    with pytest.raises(F.FeatureError) as e:
        F.validate_vector({**GOOD, "outcome_cause": 1})
    assert e.value.details["unexpected"] == ["outcome_cause"]


def test_validation_returns_plain_integers_and_accepts_whole_floats():
    out = F.validate_vector({**GOOD, "lead_days": 5.0})
    assert out == GOOD and all(type(v) is int for v in out.values())


def test_validation_can_use_a_loaded_models_own_bounds():
    with pytest.raises(F.FeatureError, match="range"):
        F.validate_vector(GOOD, bounds={**F.BOUNDS, "lead_days": [0, 3]})


def test_lead_days_counts_calendar_days_not_elapsed_hours():
    assert F.lead_days(date(2026, 8, 10), date(2026, 8, 3)) == 7
    assert F.lead_days(date(2026, 8, 10), date(2026, 8, 10)) == 0
    with pytest.raises(F.FeatureError, match="after the visit"):
        F.lead_days(date(2026, 8, 10), date(2026, 8, 11))


def test_a_late_evening_cutoff_before_a_morning_visit_is_one_day_as_in_training():
    start = datetime(2026, 8, 11, 9, 0, tzinfo=ZoneInfoFor(NY))
    cutoff = datetime(2026, 8, 10, 23, 30, tzinfo=ZoneInfoFor(NY))
    assert (start - cutoff).days == 0  # what counting elapsed time would say
    v = F.build_vector(start=start, cutoff=cutoff, tz=NY, prior_missed=0, contacts_before=0, travel_minutes=10, reminder_optin=0)
    assert v["lead_days"] == 1


def test_dates_are_taken_in_the_visits_time_zone_not_utc():
    # 23:30 on Aug 10 in New York is already Aug 11 in UTC; the visit is Aug 11 09:00 New York.
    cutoff = datetime(2026, 8, 11, 3, 30, tzinfo=UTC)
    start = datetime(2026, 8, 11, 13, 0, tzinfo=UTC)
    assert F.local_date(cutoff, NY) == date(2026, 8, 10)
    assert F.build_vector(start=start, cutoff=cutoff, tz=NY, prior_missed=0, contacts_before=0, travel_minutes=10,
                          reminder_optin=0)["lead_days"] == 1


def test_naive_times_are_refused():
    with pytest.raises(F.FeatureError, match="timezone-aware"):
        F.local_date(datetime(2026, 8, 10, 9, 0), NY)


def test_travel_minutes_come_from_the_latest_fact_before_the_cutoff():
    cutoff = datetime(2026, 10, 1, 15, tzinfo=UTC)
    facts = [
        {"patient_ref": "pt-1", "travel_minutes": 20, "occurred_at": "2026-09-01T15:00:00+00:00"},
        {"patient_ref": "pt-1", "travel_minutes": 40, "occurred_at": "2026-09-02T15:00:00+00:00"},
        {"patient_ref": "pt-1", "travel_minutes": 15, "occurred_at": "2026-10-01T15:00:00+00:00"},
        {"patient_ref": "pt-other", "travel_minutes": 90, "occurred_at": "2026-09-02T15:00:00+00:00"},
    ]
    assert F.travel_minutes_before(facts, patient_ref="pt-1", cutoff=cutoff) == 40
    assert F.travel_minutes_before(facts, patient_ref="pt-missing", cutoff=cutoff) is None
    with pytest.raises(F.FeatureError) as e:
        F.travel_minutes_before(
            [{"patient_ref": "pt-1", "travel_minutes": True, "occurred_at": "2026-09-01T15:00:00+00:00"}],
            patient_ref="pt-1", cutoff=cutoff,
        )
    assert e.value.code == "integer"


def test_artifact_contract_check():
    art = {"feature_version": F.FEATURE_VERSION, "features": list(F.FEATURES), "bounds": {k: list(v) for k, v in F.BOUNDS.items()}}
    F.check_artifact_contract(art)
    for key, bad in (("feature_version", "booking-features-v0"), ("features", list(reversed(F.FEATURES))),
                     ("bounds", {**art["bounds"], "lead_days": [0, 99]})):
        with pytest.raises(F.FeatureError, match="contract differs") as e:
            F.check_artifact_contract({**art, key: bad})
        assert e.value.code == "contract"
    with pytest.raises(F.FeatureError):
        F.check_artifact_contract({})


def ZoneInfoFor(name: str):  # noqa: N802 - tiny helper kept next to its tests
    from zoneinfo import ZoneInfo

    return ZoneInfo(name)
