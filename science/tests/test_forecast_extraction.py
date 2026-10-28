from __future__ import annotations

import re

import numpy as np
import pytest

from homereach_science import extraction as X
from homereach_science import forecast as F
from homereach_science import metrics as MX


# ---- capacity forecasting baseline -----------------------------------------------------------------------------
def test_synthetic_series_is_reproducible_and_weekly():
    a, b = F.synthetic_daily_referrals(200), F.synthetic_daily_referrals(200)
    assert np.array_equal(a, b) and not np.array_equal(a, F.synthetic_daily_referrals(200, seed=1))
    assert a[2::7].mean() > 2 * a[6::7].mean()  # busy mid-week vs quiet Sunday
    with pytest.raises(ValueError):
        F.synthetic_daily_referrals(10)


def test_seasonal_baselines_beat_the_flat_mean_and_are_scored_against_seasonal_naive():
    r = F.rolling_origin(F.synthetic_daily_referrals(280))
    m = r["models"]
    assert m["seasonal_mean_4w"]["mae"] < m["mean"]["mae"] * 0.6
    assert m["seasonal_mean_4w"]["mae"] < m["moving_average_14"]["mae"]
    assert m["seasonal_mean_4w"]["mase"] < m["seasonal_naive"]["mase"] < 1.2  # averaging weeks removes noise from the naive copy
    assert r["origins"] >= 20


def test_forecasts_use_only_the_past():
    s = F.synthetic_daily_referrals(120)
    base = {k: f(s[:90], 7) for k, f in F.MODELS.items()}
    future_changed = s.copy()
    future_changed[90:] = 9999
    for k, f in F.MODELS.items():
        assert np.array_equal(f(future_changed[:90], 7), base[k]), k
    with pytest.raises(ValueError):
        F.rolling_origin(s[:50], horizon=7)


def test_intervals_are_honest_out_of_sample_and_flag_capacity():
    s = F.synthetic_daily_referrals(400)
    cov = F.interval_coverage(s, level=0.8)
    assert 0.65 <= cov <= 0.95, cov  # near nominal, measured on origins the intervals never saw
    hist = s[:300]
    lo, hi = F.interval(F.seasonal_mean(hist, 7), F.rolling_origin(hist)["residuals"])
    assert (lo <= hi).all() and (lo >= 0).all()
    assert F.capacity_flags(np.array([10.0, 30.0, 12.0]), capacity_per_day=20) == [1]


# ---- extraction evaluation harness -----------------------------------------------------------------------------
DOCS = [
    X.Doc("d1", "Referral for skilled nursing. Language: Spanish. Interpreter needed: yes. Start of care 2026-10-21.",
          {"service": "skilled nursing", "language": "Spanish", "interpreter_needed": "yes", "start_of_care_date": "2026-10-21"}),
    X.Doc("d2", "Referral for wound care. Language: English. Interpreter needed: no.",
          {"service": "wound care", "language": "English", "interpreter_needed": "no", "start_of_care_date": None}),
    X.Doc("d3", "Referral for physical therapy. Language: English. Start of care 2026-10-25.",
          {"service": "physical therapy", "language": "English", "interpreter_needed": None, "start_of_care_date": "2026-10-25"}),
]
META = X.RunMeta("example-model", "2026-09-01-snapshot", "Extract the four fields. Abstain when unsure.")


class RuleExtractor:
    def extract(self, text: str) -> dict[str, X.Prediction]:
        def grab(pat: str) -> X.Prediction:
            m = re.search(pat, text, re.I)
            return X.Prediction(m.group(1).strip(), 0.95) if m else X.Prediction(None, 0.0)
        return {"service": grab(r"for ([a-z ]+?)\."), "language": grab(r"Language: (\w+)"),
                "interpreter_needed": grab(r"Interpreter needed: (\w+)"), "start_of_care_date": grab(r"Start of care (\d{4}-\d{2}-\d{2})")}


class Guesser:
    """Always fills every field with a plausible value: the unsafe behaviour the harness must expose."""
    def extract(self, text: str) -> dict[str, X.Prediction]:
        return {"service": X.Prediction("skilled nursing", 0.99), "language": X.Prediction("English", 0.99),
                "interpreter_needed": X.Prediction("no", 0.99), "start_of_care_date": X.Prediction("2026-10-21", 0.99)}


def test_good_extractor_is_accurate_and_never_invents():
    r = X.evaluate(RuleExtractor(), DOCS, META)
    assert r["unsafe_fill_rate"] == 0.0 and r["meets_unsafe_limit"] is True
    assert r["fields"]["start_of_care_date"]["recall"] == 1.0 and r["fields"]["start_of_care_date"]["invented"] == 0
    assert "never completes a verification" in r["policy"]
    assert len(r["run"]["prompt_sha256"]) == 64 and r["run"]["model_pin"] == "2026-09-01-snapshot"


def test_guessing_extractor_is_flagged_for_wrong_and_invented_values():
    r = X.evaluate(Guesser(), DOCS, META)
    assert r["fields"]["interpreter_needed"]["invented"] == 1  # d3 has no interpreter statement
    assert r["fields"]["start_of_care_date"]["invented"] == 1  # d2 has no start date
    assert r["fields"]["service"]["wrong"] == 2
    assert r["meets_unsafe_limit"] is False and r["unsafe_fill_rate"] > 0.3


def test_low_confidence_values_are_abstentions_routed_to_a_human():
    class Unsure:
        def extract(self, text: str) -> dict[str, X.Prediction]:
            return {f: X.Prediction("whatever", 0.4) for f in X.FIELDS}
    r = X.evaluate(Unsure(), DOCS, META)
    assert r["unsafe_fill_rate"] == 0.0 and all(v["low_confidence_routed_to_human"] == 3 for v in r["fields"].values())
    assert r["fields"]["service"]["abstained_when_present"] == 3


def test_unapproved_equity_attributes_are_not_features_and_risk_is_not_benefit():
    from homereach_science.features import equity_attributes
    from homereach_science.splits import feedback_contaminated

    status = equity_attributes()
    assert status["approved"] == [] and status["reported"] == ["language", "region"]
    assert "age_band" in status["proposed"]
    assert feedback_contaminated([{"appointment_id": "a", "support_before_label": True}]) == ["a"]
    assert feedback_contaminated([{"appointment_id": "b"}]) == []
    order = MX.rank_by_risk(np.array([0.2, 0.9, 0.4]))
    assert list(order) == [1, 2, 0]
    with pytest.raises(ValueError, match="not an estimate"):
        MX.support_benefit(np.array([0.9]))


def test_the_fictional_gold_report_is_not_an_acceptance():
    report = X.synthetic_gold_report()
    assert report["accepted"] is False
    assert report["run"]["model_pin"] == "2026-10-27"
    assert report["run"]["documents"] == 3
    assert "not accepted" in report["acceptance"]
    assert report["ocr_connected"] is False


def test_unpinned_models_missing_ocr_and_unverifiable_gold_are_refused():
    for bad in (X.RunMeta("example-model", "latest", "p"), X.RunMeta("gpt-latest", "v1", "p"), X.RunMeta("m", "", "p"), X.RunMeta("m", "v1", " ")):
        with pytest.raises(ValueError):
            X.evaluate(RuleExtractor(), DOCS, bad)
    scanned = [X.Doc("s1", "Referral for wound care.", {"service": "wound care"}, born_digital=False)]
    with pytest.raises(ValueError, match="OCR"):
        X.evaluate(RuleExtractor(), scanned, META)
    X.evaluate(RuleExtractor(), scanned, X.RunMeta("m", "v1", "p", "example-ocr", "3.2"))
    with pytest.raises(ValueError, match="not present"):
        X.evaluate(RuleExtractor(), [X.Doc("x", "Referral for wound care.", {"service": "cardiology"})], META)
    with pytest.raises(ValueError, match="unknown field"):
        X.validate_gold([X.Doc("x", "t", {"diagnosis": "t"})])
