"""Baselines and candidates: prevalence, an operational heuristic, calibrated logistic regression and a random forest.
Base models train on the training cohort ONLY; sigmoid (Platt) calibration is fit on the independent calibration cohort."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression

from .generate import SEED
from .metrics import fit_logistic_1d, logit, sigmoid


def heuristic_score(rows: list[dict]) -> np.ndarray:
    """Operational rule of thumb a coordinator might use; a ranking only, NOT a probability."""
    return np.array([2 * r["prior_missed"] + (r["contacts_before"] >= 3) + (r["lead_days"] > 14) + (r["reminder_optin"] == 0)
                     for r in rows], dtype=float)


@dataclass
class CalibratedLogistic:
    features: tuple[str, ...]
    mean: np.ndarray
    scale: np.ndarray
    coef: np.ndarray
    intercept: float
    cal_a: float = 1.0
    cal_b: float = 0.0

    def decision(self, X: np.ndarray) -> np.ndarray:
        return ((X - self.mean) / self.scale) @ self.coef + self.intercept

    def predict(self, X: np.ndarray) -> np.ndarray:
        return sigmoid(self.cal_a * self.decision(X) + self.cal_b)


def fit_logistic(X: np.ndarray, y: np.ndarray, features: tuple[str, ...]) -> CalibratedLogistic:
    mean = X.mean(axis=0)
    scale = X.std(axis=0)
    scale = np.where(scale == 0, 1.0, scale)
    lr = LogisticRegression(C=1.0, solver="lbfgs", tol=1e-12, max_iter=10000)
    lr.fit((X - mean) / scale, y)
    return CalibratedLogistic(features, mean, scale, lr.coef_[0].astype(float), float(lr.intercept_[0]))


def calibrate(model: CalibratedLogistic, X_cal: np.ndarray, y_cal: np.ndarray) -> CalibratedLogistic:
    a, b = fit_logistic_1d(model.decision(X_cal), y_cal)
    model.cal_a, model.cal_b = a, b
    return model


@dataclass
class CalibratedForest:
    forest: RandomForestClassifier
    cal_a: float = 1.0
    cal_b: float = 0.0

    def predict(self, X: np.ndarray) -> np.ndarray:
        raw = self.forest.predict_proba(X)[:, 1]
        return sigmoid(self.cal_a * logit(raw, 1e-4) + self.cal_b)


def fit_forest(X: np.ndarray, y: np.ndarray, X_cal: np.ndarray, y_cal: np.ndarray) -> CalibratedForest:
    rf = RandomForestClassifier(n_estimators=300, min_samples_leaf=25, max_features="sqrt", random_state=SEED, n_jobs=1)
    rf.fit(X, y)
    model = CalibratedForest(rf)
    raw = rf.predict_proba(X_cal)[:, 1]
    model.cal_a, model.cal_b = fit_logistic_1d(logit(raw, 1e-4), y_cal)
    return model
