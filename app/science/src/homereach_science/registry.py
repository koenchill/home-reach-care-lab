"""Signed model-registry artifact. Serving loads ONLY this file (pure arithmetic, no sklearn) and verifies its digest and
HMAC before use. Floats are rounded to 6 places before hashing so the digest reproduces across machines.

The committed artifact is signed with a DEV-ONLY key and is marked `synthetic_demo_only`. Production artifacts must be signed
by a key held in a managed KMS after the independent approval record exists (human gate H5.1); nothing here approves a model."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
from typing import Any

from .experiment import INTENDED_USE, PROHIBITED_USES, Result
from .features import BOUNDS, FEATURE_VERSION, FEATURES, validate_vector

SCHEMA = "homereach.model-artifact/1"
DEV_KEY_ID = "dev-synthetic"
DEV_SIGNING_KEY = b"homereach-synthetic-dev-signing-key--not-for-production"


def signing_key() -> bytes:
    env = os.environ.get("HOMEREACH_REGISTRY_SIGNING_KEY")
    return env.encode() if env else DEV_SIGNING_KEY


def _round(o: Any, nd: int = 6) -> Any:
    if isinstance(o, bool) or o is None or isinstance(o, (str, int)):
        return o
    if isinstance(o, float):
        if math.isnan(o) or math.isinf(o):
            return None
        r = round(o, nd)
        return 0.0 if r == 0 else r  # normalize -0.0
    if isinstance(o, dict):
        return {str(k): _round(v, nd) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_round(v, nd) for v in o]
    if hasattr(o, "item"):
        return _round(o.item(), nd)
    raise TypeError(f"cannot canonicalize {type(o)}")


def canonical(o: Any) -> str:
    return json.dumps(_round(o), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest_payload(payload: dict) -> str:
    return hashlib.sha256(canonical(payload).encode()).hexdigest()


def _sign(digest: str, key: bytes) -> str:
    return hmac.new(key, digest.encode(), hashlib.sha256).hexdigest()


def score_from_payload(a: dict, values: dict[str, object]) -> float:
    """Reference scorer shared by tests and the backend scoring service."""
    v = validate_vector(values)
    z = a["intercept"]
    for f, coef, mean, scale in zip(a["features"], a["coefficients"], a["scaler"]["mean"], a["scaler"]["scale"], strict=True):
        z += coef * (v[f] - mean) / scale
    t = a["calibration"]["a"] * z + a["calibration"]["b"]
    return 1.0 / (1.0 + math.exp(-t))


def build_artifact(result: Result, key: bytes | None = None) -> dict[str, Any]:
    m = result.model
    report = result.report
    payload: dict[str, Any] = {
        "schema": SCHEMA,
        "model_kind": "calibrated_logistic",
        "feature_version": FEATURE_VERSION,
        "model_version": f"booking-logreg-{result.dataset.digest[:8]}",
        "features": list(FEATURES),
        "bounds": {k: list(v) for k, v in BOUNDS.items()},
        "scaler": {"mean": [float(x) for x in m.mean], "scale": [float(x) for x in m.scale]},
        "coefficients": [float(x) for x in m.coef],
        "intercept": float(m.intercept),
        "calibration": {"method": "sigmoid (Platt) fit on the calibration cohort", "a": float(m.cal_a), "b": float(m.cal_b)},
        "operating_point": {"threshold": result.operating_point["threshold"],
                            "support_capacity_fraction": result.operating_point["support_capacity_fraction"],
                            "illustrative": True},
        "dataset_digest_sha256": result.dataset.digest,
        "selection": {"chosen": result.selection["chosen"], "rule": result.selection["rule"],
                      "validation_average_precision": report["validation"]["calibrated_logistic"]["average_precision"]},
        "intended_use": INTENDED_USE,
        "prohibited_uses": list(PROHIBITED_USES),
        "approval": {"status": "synthetic_demo_only", "approved_by": None, "approved_at": None,
                     "requires": ["independent reviewer approval record (H5.1)", "clinical review", "privacy review",
                                  "KMS-held signing key"]},
        "expires_after_days": 90,
    }
    test_rows = [r for r in result.dataset.rows if r["cohort"] == "test" and r["label_known"] == 1][:12]
    payload["golden_vectors"] = [
        {"features": {f: r[f] for f in FEATURES}, "expected_probability": round(score_from_payload(payload, {f: r[f] for f in FEATURES}), 6)}
        for r in test_rows
    ]
    payload = _round(payload)
    digest = digest_payload(payload)
    return {**payload, "digest_sha256": digest,
            "signature": {"alg": "HMAC-SHA256", "key_id": DEV_KEY_ID, "value": _sign(digest, key or signing_key())}}


def verify_artifact(artifact: dict, key: bytes | None = None) -> None:
    """Raises ValueError on any tampering (payload, digest or signature) or if golden vectors do not reproduce."""
    body = {k: v for k, v in artifact.items() if k not in ("digest_sha256", "signature")}
    if artifact.get("schema") != SCHEMA:
        raise ValueError("unknown artifact schema")
    if digest_payload(body) != artifact.get("digest_sha256"):
        raise ValueError("artifact digest mismatch (content changed)")
    sig = artifact.get("signature", {}).get("value", "")
    if not hmac.compare_digest(sig, _sign(artifact["digest_sha256"], key or signing_key())):
        raise ValueError("artifact signature invalid")
    for g in artifact["golden_vectors"]:
        if abs(score_from_payload(artifact, g["features"]) - g["expected_probability"]) > 5e-6:
            raise ValueError("golden vector mismatch (serving math drifted from training)")
