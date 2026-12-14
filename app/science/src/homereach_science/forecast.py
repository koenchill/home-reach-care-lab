"""Capacity-forecasting BASELINE on synthetic daily referral counts (phase 5).

Purpose: give any later model something honest to beat. Every forecast at origin t uses only `series[:t]` (no look-ahead),
accuracy is reported as MAE and MASE against the in-sample seasonal-naive error, and prediction intervals come from the
empirical rolling-origin residuals with their coverage reported. A forecast informs a human capacity conversation; nothing
here reallocates clinicians or changes a queue."""

from __future__ import annotations

import numpy as np

PERIOD = 7


def synthetic_daily_referrals(days: int, seed: int = 20261017) -> np.ndarray:
    """Weekly seasonality (busy mid-week), a mild trend and Poisson noise. SYNTHETIC: not a claim about any real service."""
    if days < 2 * PERIOD:
        raise ValueError("need at least two weeks of history")
    rng = np.random.default_rng(seed)
    t = np.arange(days)
    weekly = np.array([14, 18, 20, 19, 16, 7, 5], dtype=float)[t % PERIOD]
    return rng.poisson(weekly * (1 + 0.002 * t)).astype(float)


def mean_forecast(history: np.ndarray, horizon: int) -> np.ndarray:
    return np.full(horizon, history.mean())


def moving_average(history: np.ndarray, horizon: int, window: int = 14) -> np.ndarray:
    return np.full(horizon, history[-window:].mean())


def seasonal_naive(history: np.ndarray, horizon: int) -> np.ndarray:
    return np.array([history[len(history) - PERIOD + (h % PERIOD)] for h in range(horizon)])


def seasonal_mean(history: np.ndarray, horizon: int, weeks: int = 4) -> np.ndarray:
    n = len(history)
    out = []
    for h in range(horizon):
        idx = [n - PERIOD * k + (h % PERIOD) for k in range(1, weeks + 1) if n - PERIOD * k + (h % PERIOD) < n]
        out.append(history[idx].mean())
    return np.array(out)


MODELS = {"mean": mean_forecast, "moving_average_14": moving_average, "seasonal_naive": seasonal_naive, "seasonal_mean_4w": seasonal_mean}


def rolling_origin(series: np.ndarray, horizon: int = 7, min_train: int = 8 * PERIOD, step: int = PERIOD) -> dict:
    """Evaluate each model over successive origins. Returns per-model MAE and MASE plus residuals for the interval estimate."""
    if horizon < 1 or min_train + horizon > len(series):
        raise ValueError("series too short for the requested horizon and training window")
    errs: dict[str, list[float]] = {m: [] for m in MODELS}
    resid: list[float] = []
    for origin in range(min_train, len(series) - horizon + 1, step):
        hist, actual = series[:origin], series[origin:origin + horizon]
        for name, f in MODELS.items():
            e = actual - f(hist, horizon)
            errs[name].extend(np.abs(e).tolist())
            if name == "seasonal_mean_4w":
                resid.extend(e.tolist())
    scale = float(np.mean(np.abs(series[PERIOD:] - series[:-PERIOD])))  # in-sample seasonal-naive MAE
    models = {m: {"mae": round(float(np.mean(v)), 4), "mase": round(float(np.mean(v)) / scale, 4)} for m, v in errs.items()}
    return {"horizon": horizon, "origins": len(errs["mean"]) // horizon, "models": models, "residuals": resid, "mase_scale": round(scale, 4)}


def interval(point: np.ndarray, residuals: list[float], level: float = 0.8) -> tuple[np.ndarray, np.ndarray]:
    lo_q, hi_q = (1 - level) / 2, 1 - (1 - level) / 2
    lo, hi = np.quantile(residuals, [lo_q, hi_q])
    return np.maximum(point + lo, 0), point + hi


def interval_coverage(series: np.ndarray, horizon: int = 7, level: float = 0.8, min_train: int = 8 * PERIOD) -> float:
    """Out-of-sample coverage: intervals built from residuals available BEFORE each origin, scored on that origin's actuals."""
    hits = total = 0
    for origin in range(min_train + 4 * PERIOD, len(series) - horizon + 1, PERIOD):
        past = rolling_origin(series[:origin], horizon, min_train)["residuals"]
        lo, hi = interval(seasonal_mean(series[:origin], horizon), past, level)
        actual = series[origin:origin + horizon]
        hits += int(np.sum((actual >= lo) & (actual <= hi)))
        total += horizon
    return hits / total


def capacity_flags(upper: np.ndarray, capacity_per_day: float) -> list[int]:
    """Day offsets where even the upper bound would be absorbed vs. exceeded: a prompt for a human capacity review."""
    return [i for i, u in enumerate(upper) if u > capacity_per_day]
