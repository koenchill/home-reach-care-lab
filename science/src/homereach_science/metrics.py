"""Evaluation metrics. Ranking metrics lead (average precision, recall at capacity); probability accuracy is secondary context."""

from __future__ import annotations

import numpy as np
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score


def logit(p: np.ndarray, eps: float = 1e-6) -> np.ndarray:
    p = np.clip(p, eps, 1 - eps)
    return np.log(p / (1 - p))


def sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-z))


def fit_logistic_1d(x: np.ndarray, y: np.ndarray, iters: int = 100) -> tuple[float, float]:
    """Newton-Raphson for p = sigmoid(a*x + b) with a tiny ridge for stability. Deterministic float64 (no solver variance)."""
    a, b = 1.0, 0.0
    for _ in range(iters):
        p = sigmoid(a * x + b)
        w = p * (1 - p) + 1e-12
        g = np.array([np.sum((p - y) * x) + 1e-8 * a, np.sum(p - y)])
        h = np.array([[np.sum(w * x * x) + 1e-8, np.sum(w * x)], [np.sum(w * x), np.sum(w)]])
        step = np.linalg.solve(h, g)
        a, b = a - step[0], b - step[1]
        if np.max(np.abs(step)) < 1e-12:
            break
    return float(a), float(b)


def intercept_given_slope_one(z: np.ndarray, y: np.ndarray, iters: int = 100) -> float:
    """Calibration-in-the-large: intercept with the slope fixed at 1 (offset model)."""
    b = 0.0
    for _ in range(iters):
        p = sigmoid(z + b)
        step = np.sum(p - y) / (np.sum(p * (1 - p)) + 1e-12)
        b -= step
        if abs(step) < 1e-12:
            break
    return float(b)


def calibration(p: np.ndarray, y: np.ndarray, bins: int = 10) -> dict:
    z = logit(p)
    slope, intercept_free = fit_logistic_1d(z, y)
    order = np.argsort(p, kind="stable")
    parts = np.array_split(order, bins)
    reliability = [
        {"n": int(len(ix)), "mean_predicted": float(p[ix].mean()), "observed": float(y[ix].mean()),
         "lo": float(p[ix].min()), "hi": float(p[ix].max())}
        for ix in parts if len(ix)
    ]
    return {"slope": slope, "intercept_slope_free": intercept_free, "intercept_in_the_large": intercept_given_slope_one(z, y),
            "reliability_bins": reliability,
            "note": "slope < 1 means predictions are too extreme; intercept > 0 means risk is under-predicted"}


def top_fraction(scores: np.ndarray, y: np.ndarray, frac: float) -> dict:
    k = max(1, int(np.floor(frac * len(y))))
    order = np.lexsort((np.arange(len(y)), -scores))  # score desc, stable on ties
    chosen = order[:k]
    tp = int(y[chosen].sum())
    pos = int(y.sum())
    return {"fraction": frac, "flagged": int(k), "true_positives": tp, "positives": pos,
            "precision": tp / k, "recall": tp / pos if pos else float("nan")}


def net_benefit(scores: np.ndarray, y: np.ndarray, pt: float) -> float:
    flagged = scores >= pt
    n = len(y)
    tp = float(np.sum(flagged & (y == 1)))
    fp = float(np.sum(flagged & (y == 0)))
    return tp / n - fp / n * pt / (1 - pt)


def decision_curve(p: np.ndarray, y: np.ndarray, thresholds=(0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40)) -> list[dict]:
    prev = float(y.mean())
    out = []
    for pt in thresholds:
        out.append({"threshold": pt, "model": net_benefit(p, y, pt),
                    "treat_all": prev - (1 - prev) * pt / (1 - pt), "treat_none": 0.0})
    return out


def bootstrap_ap(scores: np.ndarray, y: np.ndarray, n: int = 500, seed: int = 11) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(n):
        ix = rng.integers(0, len(y), size=len(y))
        if y[ix].sum() == 0:
            continue
        vals.append(average_precision_score(y[ix], scores[ix]))
    return float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))


def rank_by_risk(scores: np.ndarray) -> np.ndarray:
    """Highest risk first. The order is not an estimate of how much a support action would help."""
    return np.argsort(-np.asarray(scores, dtype=float))


def support_benefit(_scores: np.ndarray) -> None:
    """A risk score is not a treatment effect. There is no benefit estimate to return (Appendix A #40)."""
    raise ValueError("a risk score is not an estimate of the benefit of a support action")


def summary(p: np.ndarray, y: np.ndarray, reference_prevalence: float) -> dict:
    brier = float(brier_score_loss(y, p))
    ref = float(np.mean((reference_prevalence - y) ** 2))
    return {"n": int(len(y)), "positives": int(y.sum()), "prevalence": float(y.mean()),
            "average_precision": float(average_precision_score(y, p)), "roc_auc": float(roc_auc_score(y, p)),
            "brier": brier, "brier_reference_constant_forecast": ref,
            "brier_skill_vs_reference": 1 - brier / ref if ref else float("nan")}
