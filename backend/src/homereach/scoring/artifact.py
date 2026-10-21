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

import homereach_features as FL

from homereach.domain.errors import DomainError, ProblemCode
from homereach.security.keyring import BaseRing, as_ring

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
        """Refuse missing, extra, non-finite, fractional and out-of-range inputs (training/serving contract). The checks are the
        shared feature library's, with this model's own feature list and bounds (equal to the library's, checked at load)."""
        try:
            return FL.validate_vector(values, self.features, self.artifact["bounds"])
        except FL.FeatureError as e:
            raise DomainError(ProblemCode.VALIDATION_ERROR, str(e), e.details if e.code == "contract" else {}) from None

    def score(self, values: dict[str, Any]) -> float:
        return _score(self.artifact, self.validate_vector(values))


def _score(a: dict, v: dict[str, int]) -> float:
    z = a["intercept"]
    for f, coef, mean, scale in zip(a["features"], a["coefficients"], a["scaler"]["mean"], a["scaler"]["scale"], strict=True):
        z += coef * (v[f] - mean) / scale
    t = a["calibration"]["a"] * z + a["calibration"]["b"]
    return 1.0 / (1.0 + math.exp(-t))


SIGNATURE_ALGS = {"hmac-sha256": "HMAC-SHA256", "ed25519": "Ed25519"}  # ring algorithm -> the name the artifact records


def check_content(artifact: dict) -> str:
    """Everything about an artifact that does not depend on a key: schema, content digest, the feature contract and that the serving
    math reproduces the golden vectors. Returns the digest. Used by `verify` and by the release signer, so a model is never signed
    unless it would load."""
    body = {k: v for k, v in artifact.items() if k not in ("digest_sha256", "signature")}
    if artifact.get("schema") != SCHEMA:
        raise ModelLoadError("unknown artifact schema")
    if canonical_digest(body) != artifact.get("digest_sha256"):
        raise ModelLoadError("artifact digest mismatch (content changed)")
    try:  # the model must have been trained against the feature definition this service serves
        FL.check_artifact_contract(artifact)
    except FL.FeatureError as e:
        raise ModelLoadError(str(e)) from None
    for g in artifact["golden_vectors"]:
        got = _score(artifact, {f: int(g["features"][f]) for f in artifact["features"]})
        if abs(got - g["expected_probability"]) > 5e-6:
            raise ModelLoadError("golden vector mismatch (serving math drifted from training)")
    return artifact["digest_sha256"]


def verify(artifact: dict, key: bytes | BaseRing) -> None:
    body = {k: v for k, v in artifact.items() if k not in ("digest_sha256", "signature")}
    if artifact.get("schema") != SCHEMA:
        raise ModelLoadError("unknown artifact schema")
    if canonical_digest(body) != artifact.get("digest_sha256"):
        raise ModelLoadError("artifact digest mismatch (content changed)")
    ring = as_ring(key, "artifact")
    signature = artifact.get("signature", {})
    sig = str(signature.get("value", ""))
    kid = str(signature.get("key_id", ""))  # picks the key; the digest it signs is what is trusted
    if not ring.verify(kid, artifact["digest_sha256"].encode(), sig):
        raise ModelLoadError("artifact signature invalid")
    if signature.get("alg") != SIGNATURE_ALGS.get(ring.algorithm):
        raise ModelLoadError("artifact signature algorithm does not match the key ring")
    check_content(artifact)

def load_model(registry_dir: str | Path, now: datetime, env: str, key: bytes | BaseRing | None = None) -> LoadedModel:
    path = Path(registry_dir) / REGISTRY_FILE
    try:
        artifact = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ModelLoadError(f"cannot read model artifact: {type(e).__name__}") from None
    ring = as_ring(key or signing_key(), "artifact")
    verify(artifact, ring)
    status = artifact.get("approval", {}).get("status")
    if status not in SERVABLE_STATUSES:
        raise ModelLoadError(f"approval status '{status}' is not servable")
    if env == "production":
        if ring.algorithm != "ed25519" or ring.can_sign:
            raise ModelLoadError("production refuses model signatures that are not public-key signatures checked by a ring that cannot sign")
        if status != "approved":
            raise ModelLoadError("production refuses a model without an independent approval record")
        if artifact.get("signature", {}).get("key_id") == DEV_KEY_ID:
            raise ModelLoadError("production refuses an artifact signed with the development key")
    model = LoadedModel(artifact, artifact["digest_sha256"], now)
    return model
