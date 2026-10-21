"""Serving-side model loader. Reads ONLY the signed registry artifact (pure arithmetic, no training code or sklearn).

Before a model can score anything it must pass: schema check, content digest, HMAC signature, golden-vector reproduction,
and the environment policy below. Any failure raises and the service stays unavailable (it never falls back to another model).

Environment policy (nothing here approves a model): an artifact whose approval status is not `approved` is refused in
`production`; the dev signing key is refused in `production`; a model is also refused after `expires_after_days` from its
activation. The canonicalization below mirrors `homereach_science.registry` and is pinned by golden-vector and digest tests."""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from homereach.domain.errors import DomainError, ProblemCode
from homereach.security.keyring import KeyRing, as_ring

SCHEMA = "homereach.model-artifact/1"
REGISTRY_FILE = "booking_model.json"
DEV_KEY_ID = "dev-synthetic"
DEV_SIGNING_KEY = b"homereach-synthetic-dev-signing-key--not-for-production"
SERVABLE_STATUSES = ("synthetic_demo_only", "approved")


class ModelLoadError(RuntimeError):
    pass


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
        return 0.0 if r == 0 else r
    if isinstance(o, dict):
        return {str(k): _round(v, nd) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_round(v, nd) for v in o]
    raise TypeError(f"cannot canonicalize {type(o)}")


def canonical_digest(payload: dict) -> str:
    text = json.dumps(_round(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class LoadedModel:
    artifact: dict
    digest: str
    activated_at: datetime

    @property
    def model_version(self) -> str:
        return self.artifact["model_version"]

    @property
    def feature_version(self) -> str:
        return self.artifact["feature_version"]

    @property
    def features(self) -> tuple[str, ...]:
        return tuple(self.artifact["features"])

    @property
    def threshold(self) -> float:
        return float(self.artifact["operating_point"]["threshold"])

    @property
    def approval_status(self) -> str:
        return self.artifact["approval"]["status"]

    @property
    def demo_only(self) -> bool:
        return self.approval_status != "approved"

    @property
    def expires_at(self) -> datetime:
        return self.activated_at + timedelta(days=int(self.artifact["expires_after_days"]))

    def ensure_current(self, now: datetime) -> None:
        if now >= self.expires_at:
            raise DomainError(ProblemCode.SCORE_UNAVAILABLE, "the scoring model has expired and must be re-registered")

    def validate_vector(self, values: dict[str, Any]) -> dict[str, int]:
        """Refuse missing, extra, non-finite, fractional and out-of-range inputs (training/serving contract)."""
        names = self.features
        missing = [f for f in names if f not in values]
        extra = [k for k in values if k not in names]
        if missing or extra:
            raise DomainError(ProblemCode.VALIDATION_ERROR, "feature vector does not match the model contract",
                              {"missing": missing, "unexpected": extra})
        out: dict[str, int] = {}
        for f in names:
            v = values[f]
            lo, hi = self.artifact["bounds"][f]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or float(v) != int(v):
                raise DomainError(ProblemCode.VALIDATION_ERROR, f"feature '{f}' must be a finite integer")
            if not lo <= int(v) <= hi:
                raise DomainError(ProblemCode.VALIDATION_ERROR, f"feature '{f}' is outside the supported range [{lo}, {hi}]")
            out[f] = int(v)
        return out

    def score(self, values: dict[str, Any]) -> float:
        return _score(self.artifact, self.validate_vector(values))


def _score(a: dict, v: dict[str, int]) -> float:
    z = a["intercept"]
    for f, coef, mean, scale in zip(a["features"], a["coefficients"], a["scaler"]["mean"], a["scaler"]["scale"], strict=True):
        z += coef * (v[f] - mean) / scale
    t = a["calibration"]["a"] * z + a["calibration"]["b"]
    return 1.0 / (1.0 + math.exp(-t))


def verify(artifact: dict, key: bytes | KeyRing) -> None:
    body = {k: v for k, v in artifact.items() if k not in ("digest_sha256", "signature")}
    if artifact.get("schema") != SCHEMA:
        raise ModelLoadError("unknown artifact schema")
    if canonical_digest(body) != artifact.get("digest_sha256"):
        raise ModelLoadError("artifact digest mismatch (content changed)")
    sig = str(artifact.get("signature", {}).get("value", ""))
    kid = str(artifact.get("signature", {}).get("key_id", ""))  # picks the key; the digest it signs is what is trusted
    if not as_ring(key, "artifact").verify(kid, artifact["digest_sha256"].encode(), sig):
        raise ModelLoadError("artifact signature invalid")
    for g in artifact["golden_vectors"]:
        got = _score(artifact, {f: int(g["features"][f]) for f in artifact["features"]})
        if abs(got - g["expected_probability"]) > 5e-6:
            raise ModelLoadError("golden vector mismatch (serving math drifted from training)")


def load_model(registry_dir: str | Path, now: datetime, env: str, key: bytes | KeyRing | None = None) -> LoadedModel:
    path = Path(registry_dir) / REGISTRY_FILE
    try:
        artifact = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ModelLoadError(f"cannot read model artifact: {type(e).__name__}") from None
    verify(artifact, key or signing_key())
    status = artifact.get("approval", {}).get("status")
    if status not in SERVABLE_STATUSES:
        raise ModelLoadError(f"approval status '{status}' is not servable")
    if env == "production":
        if status != "approved":
            raise ModelLoadError("production refuses a model without an independent approval record")
        if artifact.get("signature", {}).get("key_id") == DEV_KEY_ID:
            raise ModelLoadError("production refuses an artifact signed with the development key")
    model = LoadedModel(artifact, artifact["digest_sha256"], now)
    return model
