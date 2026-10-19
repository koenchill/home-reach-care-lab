"""The executed synthetic baseline experiment (doc section 12 plus the gap fills in sections 11-13).

Order is the contract: (1) readiness and leakage checks, (2) train on the training cohort, (3) calibrate on the calibration
cohort, (4) SELECT on the validation cohort (ADR-0002: average precision, prefer the simpler calibrated logistic within 0.01 AP),
(5) choose the operating point from capacity and cost ratio on VALIDATION, (6) only then evaluate the untouched test cohort."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score

from . import metrics as MX
from .features import AUDIT_ONLY, BOUNDS, FEATURE_VERSION, FEATURES, SUSPECTED_PROXIES, matrix
from .generate import AS_OF, COHORTS, SEED, Dataset, disclosure
from .models import CalibratedLogistic, calibrate, fit_forest, fit_logistic, heuristic_score
from .splits import labelled, readiness, split

SUPPORT_CAPACITY_FRACTION = 0.20  # illustrative capacity: support offers per scored visit (replace with real daily capacity)
COST_UNNEEDED_CALL = 1.0
COST_MISSED_VISIT = 4.0
AP_PREFERENCE_MARGIN = 0.01
BRIER_PREFERENCE_MARGIN = 0.005  # the superseded rule, reported only for transparency
MIN_SUBGROUP_N = 50
MIN_SUBGROUP_POSITIVES = 10
MIN_INTERSECTION_N = 60
INTENDED_USE = ("Offer additional support (reminder call, transport help, interpreter confirmation) to a booked patient. "
                "It never changes eligibility, priority, queue order or slot access.")
PROHIBITED_USES = (
    "Denying, delaying or de-prioritizing care or scheduling access.",
    "Clearing or creating clinical holds, or any eligibility decision.",
    "Scoring patients who are not booked (the model was trained only on booked appointments).",
    "Estimating the causal benefit of a support action (a risk score is not a treatment-response estimate).",
    "Use on real patient data before independent approval (human gate H5.1).",
)


@dataclass
class Result:
    report: dict[str, Any]
    model: CalibratedLogistic
    dataset: Dataset
    operating_point: dict[str, Any]
    selection: dict[str, Any]


def source_digest() -> str:
    """Digest of the training source (newline-normalized so Windows and Linux agree)."""
    h = hashlib.sha256()
    for p in sorted(Path(__file__).parent.glob("*.py")):
        h.update(p.name.encode())
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def _xy(rows: list[dict], features=FEATURES) -> tuple[np.ndarray, np.ndarray]:
    return matrix(rows, features), np.array([r["patient_noncompletion"] for r in rows], dtype=float)


def _val_metrics(p: np.ndarray, y: np.ndarray) -> dict:
    return {"average_precision": float(average_precision_score(y, p)), "roc_auc": float(roc_auc_score(y, p)),
            "brier": float(np.mean((p - y) ** 2))}


def _select(val: dict[str, dict]) -> dict[str, Any]:
    cands = ("calibrated_logistic", "calibrated_forest")
    best_ap = max(cands, key=lambda c: val[c]["average_precision"])
    ap_gap = val[best_ap]["average_precision"] - val["calibrated_logistic"]["average_precision"]
    chosen = "calibrated_logistic" if ap_gap <= AP_PREFERENCE_MARGIN else best_ap
    best_brier = min(cands, key=lambda c: val[c]["brier"])
    old = "calibrated_logistic" if (val["calibrated_logistic"]["brier"] - val[best_brier]["brier"]) <= BRIER_PREFERENCE_MARGIN else best_brier
    return {
        "rule": "highest validation average precision; prefer calibrated logistic when within 0.01 AP of the best (ADR-0002)",
        "chosen": chosen, "best_by_ap": best_ap, "ap_gap_logistic_vs_best": ap_gap,
        "superseded_rule": "lowest validation Brier, prefer logistic within 0.005 (reported for transparency only)",
        "superseded_rule_would_choose": old, "test_cohort_used_for_selection": False,
    }


def _operating_point(p_val: np.ndarray, y_val: np.ndarray) -> dict[str, Any]:
    k = max(1, int(np.floor(SUPPORT_CAPACITY_FRACTION * len(p_val))))
    thr_capacity = float(np.sort(p_val)[::-1][k - 1])
    thr_cost = COST_UNNEEDED_CALL / (COST_UNNEEDED_CALL + COST_MISSED_VISIT)
    threshold = max(thr_capacity, thr_cost)
    flagged = p_val >= threshold
    tp = int(np.sum(flagged & (y_val == 1)))
    return {
        "threshold": float(threshold), "threshold_from_capacity": thr_capacity, "threshold_from_cost_ratio": thr_cost,
        "support_capacity_fraction": SUPPORT_CAPACITY_FRACTION, "cost_ratio_unneeded_call_to_missed_visit": [COST_UNNEEDED_CALL, COST_MISSED_VISIT],
        "chosen_on": "validation cohort (never the test cohort)",
        "validation": {"flagged_fraction": float(flagged.mean()), "precision": tp / max(1, int(flagged.sum())),
                       "recall": tp / max(1, int(y_val.sum())), "net_benefit": MX.net_benefit(p_val, y_val, thr_cost)},
        "rationale": ("The cutoff is the stricter of (a) the score of the last patient the declared support capacity can serve and "
                      "(b) the probability at which one unneeded call costs as much as 1/4 of a missed visit. Capacity and "
                      "costs here are ILLUSTRATIVE; real values must come from operations (human gate H5.1)."),
    }


def _slice(p: np.ndarray, y: np.ndarray, thr: float, mask: np.ndarray) -> dict[str, Any]:
    n = int(mask.sum())
    pos = int(y[mask].sum())
    if n < MIN_SUBGROUP_N:
        return {"n": n, "suppressed": f"n < {MIN_SUBGROUP_N}"}
    out: dict[str, Any] = {"n": n, "positives": pos, "prevalence": float(y[mask].mean()), "mean_predicted": float(p[mask].mean()),
                           "calibration_gap_observed_minus_predicted": float(y[mask].mean() - p[mask].mean()),
                           "flagged_fraction": float((p[mask] >= thr).mean())}
    if pos >= MIN_SUBGROUP_POSITIVES and pos < n:
        out["average_precision"] = float(average_precision_score(y[mask], p[mask]))
        flagged = (p[mask] >= thr)
        out["recall_at_operating_point"] = float((flagged & (y[mask] == 1)).sum() / pos)
        out["false_positive_rate"] = float((flagged & (y[mask] == 0)).sum() / max(1, int((y[mask] == 0).sum())))
    else:
        out["average_precision"] = f"suppressed (< {MIN_SUBGROUP_POSITIVES} positives)"
    return out


def _subgroups(rows: list[dict], p: np.ndarray, y: np.ndarray, thr: float) -> dict[str, Any]:
    out: dict[str, Any] = {"minimums": {"n": MIN_SUBGROUP_N, "positives": MIN_SUBGROUP_POSITIVES, "intersection_n": MIN_INTERSECTION_N},
                           "attributes_are": "audit-only; never model inputs; synthetic values do not establish fairness"}
    for attr in AUDIT_ONLY:
        vals = np.array([r[attr] for r in rows])
        out[attr] = {v: _slice(p, y, thr, vals == v) for v in sorted(set(vals))}
    lang = np.array([r["language"] for r in rows])
    reg = np.array([r["region"] for r in rows])
    inter: dict[str, Any] = {}
    for lv in sorted(set(lang)):
        for rv in sorted(set(reg)):
            m = (lang == lv) & (reg == rv)
            n = int(m.sum())
            if n >= MIN_INTERSECTION_N:
                inter[f"{lv}|{rv}"] = _slice(p, y, thr, m)
    out["language_x_region"] = {"reported_cells": inter, "withheld_cells": "cells below the predeclared minimum are not reported"}
    return out


def _proxy_analysis(train, cal, val, test, thr_from_full: float) -> dict[str, Any]:
    variants = {"full": FEATURES}
    for pr in SUSPECTED_PROXIES:
        variants[f"without_{pr}"] = tuple(f for f in FEATURES if f != pr)
    variants["without_all_suspected_proxies"] = tuple(f for f in FEATURES if f not in SUSPECTED_PROXIES)
    out: dict[str, Any] = {}
    for name, feats in variants.items():
        Xt, yt = _xy(train, feats)
        m = calibrate(fit_logistic(Xt, yt, feats), *_xy(cal, feats))
        Xv, yv = _xy(val, feats)
        Xs, ys = _xy(test, feats)
        pv, ps = m.predict(Xv), m.predict(Xs)
        out[name] = {"features": list(feats), "validation_average_precision": float(average_precision_score(yv, pv)),
                     "test_average_precision": float(average_precision_score(ys, ps)), "test_brier": float(np.mean((ps - ys) ** 2))}
    full_val = out["full"]["validation_average_precision"]
    decisions = {}
    for pr in SUSPECTED_PROXIES:
        delta = full_val - out[f"without_{pr}"]["validation_average_precision"]
        decisions[pr] = {
            "validation_ap_cost_of_dropping": float(delta),
            "recommendation": ("dropping costs little on validation; viable to drop" if delta < 0.01
                               else "dropping costs material ranking performance on validation; retain pending review"),
            "decision": "pending human review (H0.5 subgroup attribute approval and clinical/privacy lead); recorded in the model card",
        }
    return {"variants": out, "decisions": decisions,
            "note": "Travel minutes and contact attempts can stand in for neighbourhood, income or race; on real data this needs scrutiny."}


def run_experiment(dataset: Dataset) -> Result:
    rows = dataset.rows
    ready = readiness(rows)
    if not ready["passed"]:
        raise RuntimeError(f"data readiness failed: {ready['checks']}")
    cohorts = split(rows)
    train, cal, val, test = (labelled(cohorts[k]) for k in ("train", "calibration", "validation", "test"))
    Xtr, ytr = _xy(train)
    Xca, yca = _xy(cal)
    Xva, yva = _xy(val)
    Xte, yte = _xy(test)
    train_prev = float(ytr.mean())

    logistic = calibrate(fit_logistic(Xtr, ytr, FEATURES), Xca, yca)
    forest = fit_forest(Xtr, ytr, Xca, yca)
    p_val = {"calibrated_logistic": logistic.predict(Xva), "calibrated_forest": forest.predict(Xva)}
    val_metrics = {k: _val_metrics(v, yva) for k, v in p_val.items()}
    val_metrics["prevalence"] = {"average_precision": float(yva.mean())}
    hv = heuristic_score(val)
    val_metrics["operational_heuristic"] = {"average_precision": float(average_precision_score(yva, hv)),
                                            "roc_auc": float(roc_auc_score(yva, hv))}
    selection = _select(val_metrics)
    if selection["chosen"] != "calibrated_logistic":
        raise RuntimeError("selection chose a model without an exportable artifact; extend the registry before proceeding")

    op = _operating_point(p_val["calibrated_logistic"], yva)  # still validation only
    # ---- selection and operating point are frozen; the test cohort is touched below, once ------------------
    p_te = logistic.predict(Xte)
    main = MX.summary(p_te, yte, train_prev)
    main["brier_skill_vs_test_prevalence"] = 1 - main["brier"] / float(np.mean((yte.mean() - yte) ** 2))
    lo, hi = MX.bootstrap_ap(p_te, yte)
    thr = op["threshold"]
    flagged = p_te >= thr
    tp = int(np.sum(flagged & (yte == 1)))
    tm = {
        "model": "calibrated_logistic", **main,
        "average_precision_ci95": [lo, hi], "ci_note": "500 test-record resamples; not an individual confidence interval",
        "ap_vs_prevalence_ratio": main["average_precision"] / main["prevalence"],
        "calibration": MX.calibration(p_te, yte),
        "top_20_percent": MX.top_fraction(p_te, yte, 0.20),
        "at_operating_point": {"threshold": thr, "flagged_fraction": float(flagged.mean()), "true_positives": tp,
                               "precision": tp / max(1, int(flagged.sum())), "recall": tp / max(1, int(yte.sum()))},
        "decision_curve": MX.decision_curve(p_te, yte),
    }
    ht = heuristic_score(test)
    baselines = {
        "prevalence": {"average_precision": float(yte.mean()), "brier": float(np.mean((train_prev - yte) ** 2)),
                       "note": "constant forecast at the TRAINING prevalence"},
        "operational_heuristic": {"average_precision": float(average_precision_score(yte, ht)), "roc_auc": float(roc_auc_score(yte, ht)),
                                  "top_20_percent": MX.top_fraction(ht, yte, 0.20), "note": "ranking only; not a probability"},
        "calibrated_forest": {**MX.summary(forest.predict(Xte), yte, train_prev),
                              "top_20_percent": MX.top_fraction(forest.predict(Xte), yte, 0.20)},
    }
    ops_by_region = {}
    for rg in sorted({r["region"] for r in test}):
        sub = [r for r in test if r["region"] == rg and r["operational_noncompletion"] is not None]
        ops_by_region[rg] = {"n": len(sub), "operational_noncompletion_rate": float(np.mean([r["operational_noncompletion"] for r in sub]))}

    report = {
        "schema": "homereach.evaluation-report/1",
        "synthetic": True,
        "dataset": {"rows": len(rows), "digest_sha256": dataset.digest, "seed": SEED,
                    "cohorts": {c[0]: {"rows": c[1], "labelled": len(lab), "first": c[2].isoformat(), "last": c[3].isoformat()}
                                for c, lab in zip(COHORTS, (train, cal, val, test), strict=True)},
                    "as_of": AS_OF.isoformat(), "prevalence_train": train_prev},
        "readiness": ready,
        "generator_disclosure": disclosure(),
        "label_definition": {"positive": "patient no-show or patient-initiated cancellation within 48h after the booked start",
                             "unknown": "labels in a feed gap are UNKNOWN and excluded, never negative",
                             "separate_operations_label": "provider/operational noncompletion; an operations metric, never a patient attribute"},
        "features": {"version": FEATURE_VERSION, "model_inputs": list(FEATURES), "bounds": {k: list(v) for k, v in BOUNDS.items()},
                     "audit_only": list(AUDIT_ONLY)},
        "validation": val_metrics,
        "selection": selection,
        "operating_point": op,
        "test": tm,
        "baselines_on_test": baselines,
        "subgroups": _subgroups(test, p_te, yte, thr),
        "operations_metric": {"by_region": ops_by_region,
                              "note": "operations metric; not a patient attribute and never a model feature"},
        "proxy_analysis": _proxy_analysis(train, cal, val, test, thr),
        "plain_language": ("Ranking is roughly {r:.1f}x better than chance by average precision; probabilities are only modestly "
                           "better than always predicting the base rate (Brier skill vs the training-prevalence forecast "
                           "{b:.3f}). Synthetic subgroup numbers do not establish fairness.").format(
                               r=tm["ap_vs_prevalence_ratio"], b=tm["brier_skill_vs_reference"]),
        "limitations": [
            "Fictional data from a disclosed generator: model-family comparison says nothing about real data.",
            "Only booked appointments are represented; probabilities are not valid for unscheduled referred patients.",
            "Clinical utility, real-world calibration, deployment safety and causal benefit are unproven.",
            "A risk score is not an estimate of benefit from a support action; effects need the randomized design (doc section 14).",
            "Capacity and cost ratio for the operating point are illustrative and need operations input.",
            "Input bounds are a simple guard, not an out-of-distribution detector.",
        ],
        "training_source_digest": source_digest(),
    }
    return Result(report, logistic, dataset, op, selection)
