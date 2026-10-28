"""Feature definitions for training. The definitions themselves live in `homereach_features`, the one library that serving
also imports (INT-4), so training and serving cannot drift apart. This module re-exports them for the rest of `science` and
adds the numpy helper only training needs."""

from __future__ import annotations

import numpy as np
from homereach_features import (  # noqa: F401 - re-exported
    AUDIT_ONLY,
    BOUNDS,
    FEATURE_VERSION,
    FEATURES,
    FORBIDDEN_AS_FEATURE,
    PROPOSED_EQUITY_ATTRIBUTES,
    SUSPECTED_PROXIES,
    FeatureError,
    contract,
    contract_fingerprint,
    equity_attributes,
    lead_days,
    validate_vector,
)


def matrix(rows: list[dict], features: tuple[str, ...] = FEATURES) -> np.ndarray:
    return np.array([[float(r[f]) for f in features] for r in rows], dtype=float)
