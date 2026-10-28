"""Cohort assembly plus readiness, leakage and maturity checks (doc sections 11-12).

Split by patient first, then by time. A label that is unavailable is UNKNOWN and is excluded, never counted as negative."""

from __future__ import annotations

from datetime import date
from typing import Any

from .features import FEATURES, FORBIDDEN_AS_FEATURE
from .generate import AS_OF, COHORTS

ORDER = ("train", "calibration", "validation", "test")


def split(rows: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {k: [] for k in ORDER}
    for r in rows:
        out[r["cohort"]].append(r)
    return out


def labelled(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["label_known"] == 1 and r["patient_noncompletion"] is not None]


def feedback_contaminated(rows: list[dict]) -> list[str]:
    """Appointments whose label could have been changed by support given before the outcome.

    The synthetic generator does not set this flag. A row that does is named so it can be kept out of training.
    A risk model must not learn from labels that the support itself changed (Appendix A #17).
    """
    return [str(r.get("appointment_id", "")) for r in rows if r.get("support_before_label")]


def readiness(rows: list[dict]) -> dict[str, Any]:
    cohorts = split(rows)
    ranges = {k: (min(r["booked_date"] for r in v), max(r["booked_date"] for r in v)) for k, v in cohorts.items()}
    patients = {k: {r["patient_id"] for r in v} for k, v in cohorts.items()}
    overlap = sum(len(patients[a] & patients[b]) for i, a in enumerate(ORDER) for b in ORDER[i + 1:])
    ordered = all(ranges[a][1] < ranges[b][0] for a, b in zip(ORDER, ORDER[1:], strict=False))
    immature = [r["appointment_id"] for r in rows if date.fromisoformat(r["outcome_matures_by"]) > AS_OF]
    expected = {c[0]: c[1] for c in COHORTS}
    sizes_ok = {k: len(v) for k, v in cohorts.items()} == expected
    unknown = {k: sum(1 for r in v if r["label_known"] == 0) for k, v in cohorts.items()}
    bad_features = [f for f in FEATURES if f in FORBIDDEN_AS_FEATURE]
    non_int = [f for f in FEATURES if any(not isinstance(r[f], int) for r in rows)]
    test_prior = sum(1 for r in cohorts["test"] if r["prior_missed"] > 0)
    repeated_ids = len(rows) - len({r["patient_id"] for r in rows})
    checks = {
        "cohort_sizes_as_declared": sizes_ok,
        "patient_overlap_between_cohorts": overlap,
        "patient_ids_repeated_anywhere": repeated_ids,
        "cohorts_strictly_ordered_in_time": ordered,
        "all_outcomes_mature_by_as_of": not immature,
        "no_forbidden_feature_columns": not bad_features,
        "features_are_integers": not non_int,
    }
    passed = (sizes_ok and overlap == 0 and repeated_ids == 0 and ordered and not immature and not bad_features and not non_int)
    return {
        "passed": passed,
        "as_of": AS_OF.isoformat(),
        "checks": checks,
        "cohort_date_ranges": {k: [v[0], v[1]] for k, v in ranges.items()},
        "unknown_labels_excluded": unknown,
        "test_patients_with_prior_history": {"count": test_prior, "of": len(cohorts["test"]),
                                             "note": "prior_missed is counted strictly before the prediction time"},
        "selection_bias_note": "Only booked appointments are represented; probabilities are NOT valid for unscheduled referred patients.",
    }
