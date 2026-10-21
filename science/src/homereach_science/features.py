"""Versioned feature definitions shared by training and serving (doc gap fill: prevents training/serving skew).

Five declared INTEGER features, each frozen as of the prediction time (booking). Language and region are audit-only fields and
are never model inputs. Bounds are a simple input guard, not an out-of-distribution detector."""

from __future__ import annotations

import numpy as np

FEATURE_VERSION = "booking-features-v1"
FEATURES: tuple[str, ...] = ("lead_days", "prior_missed", "contacts_before", "travel_minutes", "reminder_optin")
BOUNDS: dict[str, tuple[int, int]] = {
    "lead_days": (0, 30),
    "prior_missed": (0, 6),
    "contacts_before": (0, 8),
    "travel_minutes": (3, 90),
    "reminder_optin": (0, 1),
}
AUDIT_ONLY = ("language", "region")
# Columns that exist only AFTER the prediction time and must never be features (leakage guard).
FORBIDDEN_AS_FEATURE = (
    "outcome_cause", "patient_noncompletion", "operational_noncompletion", "label_known", "cancellation_status",
    "completed", "encounter", "claim", "revised_note", "downstream_outreach",
)
SUSPECTED_PROXIES = ("travel_minutes", "contacts_before")  # may stand in for neighbourhood, income or race


def matrix(rows: list[dict], features: tuple[str, ...] = FEATURES) -> np.ndarray:
    return np.array([[float(r[f]) for f in features] for r in rows], dtype=float)


def validate_vector(values: dict[str, object]) -> dict[str, int]:
    """Serving guard: refuse missing, extra, non-finite, fractional and out-of-range inputs."""
    missing = [f for f in FEATURES if f not in values]
    extra = [k for k in values if k not in FEATURES]
    if missing or extra:
        raise ValueError(f"features must be exactly {list(FEATURES)}; missing={missing} extra={extra}")
    out: dict[str, int] = {}
    for f in FEATURES:
        v = values[f]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"{f} must be a number")
        if not np.isfinite(v) or float(v) != int(v):
            raise ValueError(f"{f} must be a finite integer")
        lo, hi = BOUNDS[f]
        if not lo <= int(v) <= hi:
            raise ValueError(f"{f} out of range [{lo}, {hi}]")
        out[f] = int(v)
    return out
