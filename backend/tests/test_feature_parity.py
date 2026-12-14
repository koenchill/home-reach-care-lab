"""INT-4: training and serving derive and check features the same way (one shared library, plus this parity test).

The synthetic training data is the reference: every row records the booking date, the visit date and the features the model was
fitted on. Here each row is re-derived the way serving derives them from raw timestamps, at the awkward hour of the day, and must
come out identical. The reverse direction (training uses the shared library, not a copy) is tested in app/science/tests."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import homereach_features as FL
import pytest

from homereach.domain.errors import DomainError
from homereach.scoring.artifact import REGISTRY_FILE, LoadedModel, ModelLoadError, load_model

from .apihelp import NOW

SCIENCE = Path(__file__).resolve().parents[2] / "app" / "science" / "artifacts"
NY = "America/New_York"


@pytest.fixture(scope="module")
def rows() -> list[dict]:
    with open(SCIENCE / "data" / "synthetic_bookings.csv", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


@pytest.fixture(scope="module")
def model() -> LoadedModel:
    return load_model(SCIENCE / "registry", NOW, "dev")


def test_the_committed_model_was_trained_against_this_feature_library(model):
    FL.check_artifact_contract(model.artifact)
    assert model.feature_version == FL.FEATURE_VERSION and model.features == FL.FEATURES


def test_every_training_row_rederives_to_identical_features_the_way_serving_does(rows, model):
    zone = ZoneInfo(NY)
    assert len(rows) > 2000
    for r in rows:
        visit = datetime.combine(date.fromisoformat(r["booked_start"]), time(9, 0), zone)
        cutoff = datetime.combine(date.fromisoformat(r["booked_date"]), time(23, 30), zone)  # awkward hour on purpose
        served = FL.build_vector(start=visit, cutoff=cutoff, tz=NY, prior_missed=int(r["prior_missed"]),
                                 contacts_before=int(r["contacts_before"]), travel_minutes=int(r["travel_minutes"]),
                                 reminder_optin=int(r["reminder_optin"]))
        trained = {f: int(r[f]) for f in FL.FEATURES}
        assert served == trained, r["appointment_id"]
        assert model.validate_vector(served) == trained  # the loaded model accepts exactly the same vector


def test_serving_and_training_refuse_the_same_inputs(model):
    good = {"lead_days": 5, "prior_missed": 1, "contacts_before": 2, "travel_minutes": 20, "reminder_optin": 1}
    bad_cases = [
        {k: v for k, v in good.items() if k != "lead_days"}, {**good, "extra": 1}, {**good, "lead_days": 5.5},
        {**good, "lead_days": float("nan")}, {**good, "lead_days": float("inf")}, {**good, "lead_days": 31},
        {**good, "reminder_optin": 2}, {**good, "travel_minutes": True}, {**good, "travel_minutes": "20"},
    ]
    for bad in bad_cases:
        with pytest.raises(FL.FeatureError):
            FL.validate_vector(bad)
        with pytest.raises(DomainError):
            model.validate_vector(bad)
    assert model.validate_vector(good) == FL.validate_vector(good) == good


@pytest.mark.parametrize("change", [
    {"feature_version": "booking-features-v2"},
    {"features": ["prior_missed", "lead_days", "contacts_before", "travel_minutes", "reminder_optin"]},
    {"bounds": {"lead_days": [0, 60], "prior_missed": [0, 6], "contacts_before": [0, 8], "travel_minutes": [3, 90], "reminder_optin": [0, 1]}},
])
def test_a_model_trained_against_another_feature_contract_is_refused_at_load(tmp_path, change):
    """Validly signed, but skewed against what this service serves: loading must fail rather than score on mismatched inputs."""
    import hashlib
    import hmac

    from homereach.scoring.artifact import DEV_SIGNING_KEY, canonical_digest

    art = json.loads((SCIENCE / "registry" / REGISTRY_FILE).read_text(encoding="utf-8"))
    art.update(change)
    body = {k: v for k, v in art.items() if k not in ("digest_sha256", "signature")}
    art["digest_sha256"] = canonical_digest(body)
    art["signature"]["value"] = hmac.new(DEV_SIGNING_KEY, art["digest_sha256"].encode(), hashlib.sha256).hexdigest()
    (tmp_path / REGISTRY_FILE).write_text(json.dumps(art), encoding="utf-8")
    with pytest.raises(ModelLoadError, match="feature contract differs"):
        load_model(tmp_path, NOW, "dev")