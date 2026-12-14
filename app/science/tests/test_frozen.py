"""The committed, frozen outputs must be internally consistent and reproducible."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from homereach_science.generate import generate
from homereach_science.registry import verify_artifact

SCIENCE = Path(__file__).resolve().parents[1]
ROOT = SCIENCE.parents[1]
ART = SCIENCE / "artifacts"


def _lf(p: Path) -> bytes:
    return p.read_bytes().replace(b"\r\n", b"\n")


def test_frozen_dataset_digest_matches_file_and_generator():
    csv = _lf(ART / "data" / "synthetic_bookings.csv")
    recorded = (ART / "data" / "synthetic_bookings.sha256").read_text(encoding="utf-8").strip()
    assert hashlib.sha256(csv).hexdigest() == recorded == generate().digest


def test_frozen_registry_artifact_is_valid_and_bound_to_the_dataset():
    artifact = json.loads((ART / "registry" / "booking_model.json").read_text(encoding="utf-8"))
    verify_artifact(artifact)
    recorded = (ART / "data" / "synthetic_bookings.sha256").read_text(encoding="utf-8").strip()
    assert artifact["dataset_digest_sha256"] == recorded
    assert artifact["approval"]["status"] == "synthetic_demo_only"  # automation never approves a model


def test_published_report_and_model_card_match_the_frozen_artifact():
    artifact = json.loads((ART / "registry" / "booking_model.json").read_text(encoding="utf-8"))
    report = json.loads((ROOT / "docs" / "evaluation" / "report.json").read_text(encoding="utf-8"))
    card = (ROOT / "docs" / "evaluation" / "model_card.md").read_text(encoding="utf-8")
    assert report["dataset"]["digest_sha256"] == artifact["dataset_digest_sha256"]
    assert report["synthetic"] is True and report["selection"]["chosen"] == artifact["selection"]["chosen"]
    assert artifact["digest_sha256"] in card and artifact["model_version"] in card
    assert report["operating_point"]["threshold"] == artifact["operating_point"]["threshold"]
