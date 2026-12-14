from __future__ import annotations

import copy
import json
import math

import homereach_features as shared
import numpy as np
import pytest

from homereach_science import features as science_features
from homereach_science import metrics as MX
from homereach_science.experiment import _select, run_experiment
from homereach_science.features import BOUNDS, FEATURES, validate_vector
from homereach_science.generate import COHORTS, Dataset, digest_of, disclosure, generate, load_csv
from homereach_science.modelcard import render
from homereach_science.registry import (
    DEV_SIGNING_KEY,
    build_artifact,
    canonical,
    score_from_payload,
    verify_artifact,
)
from homereach_science.run import main as run_main
from homereach_science.splits import labelled, readiness


@pytest.fixture(scope="module")
def ds() -> Dataset:
    return generate()


@pytest.fixture(scope="module")
def result(ds):
    return run_experiment(ds)


@pytest.fixture(scope="module")
def artifact(result):
    return build_artifact(result)


# ---- generator --------------------------------------------------------------------------------------------------
def test_generator_is_deterministic_and_digest_matches_csv(ds):
    again = generate()
    assert again.csv_text == ds.csv_text and again.digest == ds.digest == digest_of(ds.csv_text)
    assert len(ds.rows) == 4400 and len(load_csv(ds.csv_text)) == 4400


def test_cohorts_match_the_documented_design(ds):
    counts = {c[0]: sum(1 for r in ds.rows if r["cohort"] == c[0]) for c in COHORTS}
    assert counts == {"train": 2500, "calibration": 600, "validation": 600, "test": 700}
    assert len({r["patient_id"] for r in ds.rows}) == 4400  # each row is a separate artificial patient
    assert all(r["patient_id"].startswith("SYN-P-") for r in ds.rows)


def test_features_are_integers_in_bounds_and_labels_are_never_features(ds):
    for r in ds.rows:
        for f in FEATURES:
            lo, hi = BOUNDS[f]
            assert isinstance(r[f], int) and lo <= r[f] <= hi
    assert not set(FEATURES) & {"language", "region", "patient_noncompletion", "outcome_cause"}


def test_unknown_labels_are_excluded_not_negative(ds):
    unknown = [r for r in ds.rows if r["label_known"] == 0]
    assert unknown and all(r["patient_noncompletion"] is None and r["outcome_cause"] == "unknown" for r in unknown)
    train = [r for r in ds.rows if r["cohort"] == "train"]
    assert len(labelled(train)) == len(train) - sum(1 for r in train if r["label_known"] == 0)


def test_operations_label_is_separate_and_mutually_exclusive(ds):
    both = [r for r in ds.rows if r["patient_noncompletion"] == 1 and r["operational_noncompletion"] == 1]
    assert both == []
    assert any(r["operational_noncompletion"] == 1 for r in ds.rows)


def test_generator_disclosure_states_the_logistic_construction():
    d = disclosure()
    assert "logistic" in d["summary"] and "expected to perform well" in d["implication"]
    assert d["coefficients"]["frailty_sd"] > 0


# ---- readiness and leakage ----------------------------------------------------------------------------------------
def test_readiness_passes_on_the_generated_data(ds):
    r = readiness(ds.rows)
    assert r["passed"] and r["checks"]["patient_overlap_between_cohorts"] == 0 and r["checks"]["all_outcomes_mature_by_as_of"]
    assert r["test_patients_with_prior_history"]["count"] > 0


def test_readiness_detects_patient_leakage_immaturity_and_disorder(ds):
    rows = copy.deepcopy(ds.rows)
    test_row = next(r for r in rows if r["cohort"] == "test")
    train_row = next(r for r in rows if r["cohort"] == "train")
    test_row["patient_id"] = train_row["patient_id"]  # same patient in two cohorts
    assert not readiness(rows)["passed"]

    rows = copy.deepcopy(ds.rows)
    rows[-1]["outcome_matures_by"] = "2026-12-01"  # label not yet mature
    assert readiness(rows)["checks"]["all_outcomes_mature_by_as_of"] is False

    rows = copy.deepcopy(ds.rows)
    next(r for r in rows if r["cohort"] == "train")["booked_date"] = "2026-08-15"  # time order broken
    assert readiness(rows)["checks"]["cohorts_strictly_ordered_in_time"] is False


# ---- metrics ----------------------------------------------------------------------------------------------------------
def test_calibration_slope_is_about_one_for_well_calibrated_predictions():
    rng = np.random.default_rng(1)
    p = rng.uniform(0.02, 0.5, 20000)
    y = (rng.random(20000) < p).astype(float)
    c = MX.calibration(p, y)
    assert abs(c["slope"] - 1) < 0.08 and abs(c["intercept_in_the_large"]) < 0.08


def test_calibration_slope_below_one_for_overconfident_predictions():
    rng = np.random.default_rng(2)
    true_p = rng.uniform(0.05, 0.3, 20000)
    y = (rng.random(20000) < true_p).astype(float)
    over = np.clip(0.17 + (true_p - 0.17) * 3, 0.001, 0.999)
    assert MX.calibration(over, y)["slope"] < 0.6


def test_top_fraction_and_net_benefit_formulas():
    s = np.array([0.9, 0.8, 0.7, 0.2, 0.1, 0.05])
    y = np.array([1.0, 0, 1, 0, 0, 1])
    t = MX.top_fraction(s, y, 0.5)
    assert (t["flagged"], t["true_positives"], t["positives"]) == (3, 2, 3) and math.isclose(t["precision"], 2 / 3)
    assert math.isclose(MX.net_benefit(s, y, 0.5), 2 / 6 - 1 / 6 * 1.0)
    dc = MX.decision_curve(s, y, thresholds=(0.5,))[0]
    assert math.isclose(dc["treat_all"], 0.5 - 0.5 * 1.0) and dc["treat_none"] == 0.0


# ---- experiment ---------------------------------------------------------------------------------------------------------
def test_selection_rule_prefers_simple_logistic_within_margin_and_reports_old_rule():
    val = {"calibrated_logistic": {"average_precision": 0.20, "brier": 0.11},
           "calibrated_forest": {"average_precision": 0.205, "brier": 0.109}}
    assert _select(val)["chosen"] == "calibrated_logistic"  # within 0.01 AP
    val["calibrated_forest"]["average_precision"] = 0.25
    s = _select(val)
    assert s["chosen"] == "calibrated_forest" and s["superseded_rule_would_choose"] == "calibrated_logistic"
    assert s["test_cohort_used_for_selection"] is False


def test_test_cohort_cannot_influence_selection_operating_point_or_model(ds, result, artifact):
    tampered_rows = copy.deepcopy(ds.rows)
    rng = np.random.default_rng(5)
    for r in tampered_rows:
        if r["cohort"] == "test" and r["label_known"] == 1:
            r["patient_noncompletion"] = int(rng.random() < 0.5)
    alt = run_experiment(Dataset(ds.csv_text, ds.digest, tampered_rows))
    assert alt.selection == result.selection
    assert alt.operating_point["threshold"] == result.operating_point["threshold"]
    assert np.allclose(alt.model.coef, result.model.coef) and alt.model.cal_a == result.model.cal_a
    assert alt.report["test"]["average_precision"] != result.report["test"]["average_precision"]  # only the test report moves


def test_report_contains_everything_the_doc_requires(result):
    r = result.report
    t = r["test"]
    assert {"slope", "intercept_in_the_large", "intercept_slope_free", "reliability_bins"} <= set(t["calibration"])
    assert len(t["calibration"]["reliability_bins"]) == 10
    assert t["decision_curve"] and "brier_skill_vs_reference" in t and t["average_precision_ci95"][0] < t["average_precision"] < t["average_precision_ci95"][1]
    assert r["operating_point"]["chosen_on"].startswith("validation") and "ILLUSTRATIVE" in r["operating_point"]["rationale"]
    assert set(r["baselines_on_test"]) == {"prevalence", "operational_heuristic", "calibrated_forest"}
    assert {"language", "region", "language_x_region", "minimums"} <= set(r["subgroups"])
    assert set(r["proxy_analysis"]["variants"]) >= {"full", "without_travel_minutes", "without_contacts_before", "without_all_suspected_proxies"}
    assert all("pending human review" in d["decision"] for d in r["proxy_analysis"]["decisions"].values())
    assert r["generator_disclosure"] and r["limitations"] and r["training_source_digest"]
    assert "fairness" in r["plain_language"]


def test_subgroup_cells_below_minimum_are_withheld_or_suppressed(result):
    sg = result.report["subgroups"]
    for cell in sg["language_x_region"]["reported_cells"].values():
        assert cell["n"] >= sg["minimums"]["intersection_n"]
    for attr in ("language", "region"):
        for v in sg[attr].values():
            assert "suppressed" in v or v["n"] >= sg["minimums"]["n"]


def test_model_card_has_the_required_sections(result, artifact):
    card = render(json.loads(canonical(result.report)), artifact)
    for heading in ("Intended use", "Prohibited uses", "Training population and dates", "Label", "Features and excluded proxies",
                    "Operating point", "Results on the untouched test cohort", "Subgroup results", "Known failure modes",
                    "Monitoring plan", "Ownership, approval and retirement"):
        assert f"## {heading}" in card
    assert "synthetic_demo_only" in card and "Approved by: none" in card


# ---- registry artifact ----------------------------------------------------------------------------------------------------
def test_artifact_verifies_and_serving_math_matches_training(result, artifact):
    verify_artifact(artifact)
    assert artifact["approval"]["status"] == "synthetic_demo_only" and artifact["approval"]["approved_by"] is None
    assert len(artifact["golden_vectors"]) == 12
    X = np.array([[r[f] for f in FEATURES] for r in result.dataset.rows[:50]], dtype=float)
    expected = result.model.predict(X)
    got = [score_from_payload(artifact, {f: r[f] for f in FEATURES}) for r in result.dataset.rows[:50]]
    assert np.allclose(got, expected, atol=2e-6)


def test_tampering_with_any_part_of_the_artifact_is_detected(artifact):
    for mutate in (
        lambda a: a["coefficients"].__setitem__(0, a["coefficients"][0] + 0.01),
        lambda a: a["calibration"].__setitem__("b", a["calibration"]["b"] + 0.1),
        lambda a: a["approval"].__setitem__("status", "approved"),
        lambda a: a["signature"].__setitem__("value", "0" * 64),
        lambda a: a.__setitem__("digest_sha256", "0" * 64),
    ):
        bad = copy.deepcopy(artifact)
        mutate(bad)
        with pytest.raises(ValueError):
            verify_artifact(bad)
    with pytest.raises(ValueError):
        verify_artifact(artifact, key=b"another-key")
    assert DEV_SIGNING_KEY  # the dev key is documented as non-production


def test_serving_guard_refuses_bad_inputs():
    good = {"lead_days": 5, "prior_missed": 1, "contacts_before": 2, "travel_minutes": 20, "reminder_optin": 1}
    assert validate_vector(good)["lead_days"] == 5
    for bad in (
        {k: v for k, v in good.items() if k != "lead_days"},
        {**good, "extra": 1},
        {**good, "lead_days": 5.5},
        {**good, "lead_days": float("nan")},
        {**good, "lead_days": float("inf")},
        {**good, "lead_days": 31},
        {**good, "reminder_optin": 2},
        {**good, "travel_minutes": True},
        {**good, "travel_minutes": "20"},
    ):
        with pytest.raises(ValueError):
            validate_vector(bad)


def test_canonical_json_is_stable_under_float_noise():
    assert canonical({"a": 0.1234567891}) == canonical({"a": 0.1234567891 + 1e-12})
    assert canonical({"a": -0.0}) == canonical({"a": 0.0})


# ---- CLI and frozen artifacts ------------------------------------------------------------------------------------------------
def test_cli_verify_passes_for_reproduced_artifact_and_fails_for_a_changed_one(tmp_path, artifact):
    good = tmp_path / "good.json"
    good.write_text(json.dumps(artifact), encoding="utf-8")
    assert run_main(["--verify-against", str(good)]) == 0
    changed = copy.deepcopy(artifact)
    changed["coefficients"][0] += 0.5
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(changed), encoding="utf-8")
    assert run_main(["--verify-against", str(bad)]) == 1


# ---- INT-4: training and serving share one feature definition -----------------------------------------------------
def test_training_uses_the_shared_feature_library_not_a_copy():
    for name in ("FEATURES", "BOUNDS", "FEATURE_VERSION", "AUDIT_ONLY", "FORBIDDEN_AS_FEATURE", "SUSPECTED_PROXIES", "validate_vector"):
        assert getattr(science_features, name) is getattr(shared, name), f"{name} must be the shared library's object"


def test_every_training_rows_lead_time_is_what_the_serving_derivation_gives(ds):
    """Training rows hold lead_days beside the booking date and the visit date; serving derives it from those two dates."""
    from datetime import date

    for r in ds.rows:
        derived = shared.lead_days(date.fromisoformat(r["booked_start"]), date.fromisoformat(r["booked_date"]))
        assert derived == r["lead_days"], r["appointment_id"]


def test_the_artifact_carries_exactly_the_shared_contract(artifact):
    shared.check_artifact_contract(artifact)
    assert artifact["feature_version"] == shared.FEATURE_VERSION
