"""GOV-7 mechanism: model artifacts are signed by the release pipeline's private key; serving holds public keys only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from homereach.scoring import release as R
from homereach.scoring.artifact import REGISTRY_FILE, ModelLoadError, canonical_digest, load_model, verify
from homereach.security import chainlog
from homereach.security import keyring as kr

from .apihelp import NOW
from .keyfiles import issuer_dir, make_key_dir

REG = Path(__file__).resolve().parents[2] / "app" / "science" / "artifacts" / "registry"
APPROVAL = {"status": "approved", "approved_by": "reviewer-1", "approved_at": "2026-10-01T00:00:00+00:00"}


def committed() -> dict:
    return json.loads((REG / REGISTRY_FILE).read_text(encoding="utf-8"))


def with_approval(**over) -> dict:
    a = committed()
    a["approval"] = {**a["approval"], **over}
    return a


def keys(tmp_path: Path) -> tuple[Path, Path]:
    """(release folder with the private key, API folder with the public key only)."""
    api = make_key_dir(tmp_path / "api", "r1", purposes=("artifact",), production=True)
    return issuer_dir(api), api


def sign(tmp_path: Path, artifact: dict | None = None, **kw) -> dict:
    release, _ = keys(tmp_path) if not (tmp_path / "api").exists() else (issuer_dir(tmp_path / "api"), None)
    return R.sign_artifact(artifact or with_approval(**APPROVAL), kr.load_ring_dir(release, "artifact"), recompute_digest=True, **kw)


def write(tmp_path: Path, artifact: dict) -> Path:
    d = tmp_path / "registry"
    d.mkdir(exist_ok=True)
    (d / REGISTRY_FILE).write_text(json.dumps(artifact), encoding="utf-8")
    return d


def test_a_released_artifact_loads_in_production_with_a_ring_that_cannot_sign(tmp_path):
    keys(tmp_path)
    signed = sign(tmp_path)
    ring = kr.load_ring_dir(tmp_path / "api", "artifact")
    assert not ring.can_sign
    m = load_model(write(tmp_path, signed), NOW, "production", ring)
    assert not m.demo_only and signed["signature"]["alg"] == "Ed25519" and signed["signature"]["key_id"] == "r1"


def test_the_development_artifact_is_not_accepted_by_a_production_ring(tmp_path):
    keys(tmp_path)
    ring = kr.load_ring_dir(tmp_path / "api", "artifact")
    with pytest.raises(ModelLoadError, match="signature invalid"):
        verify(committed(), ring)


def test_production_refuses_a_shared_secret_ring_even_for_a_valid_signature():
    from homereach.scoring.artifact import DEV_SIGNING_KEY

    with pytest.raises(ModelLoadError, match="not public-key signatures"):
        load_model(REG, NOW, "production", DEV_SIGNING_KEY)


def test_content_changed_after_signing_is_refused(tmp_path):
    keys(tmp_path)
    signed = sign(tmp_path)
    signed["coefficients"][0] = 9.9
    with pytest.raises(ModelLoadError, match="digest"):
        verify(signed, kr.load_ring_dir(tmp_path / "api", "artifact"))
    signed = sign(tmp_path)
    signed["approval"]["approved_by"] = "someone-else"  # the approval record is part of what is signed
    with pytest.raises(ModelLoadError, match="digest"):
        verify(signed, kr.load_ring_dir(tmp_path / "api", "artifact"))


def test_a_digest_recomputed_after_tampering_still_fails_the_signature(tmp_path):
    keys(tmp_path)
    signed = sign(tmp_path)
    signed["approval"]["approved_by"] = "someone-else"
    body = {k: v for k, v in signed.items() if k not in ("digest_sha256", "signature")}
    signed["digest_sha256"] = canonical_digest(body)
    with pytest.raises(ModelLoadError, match="signature invalid"):
        verify(signed, kr.load_ring_dir(tmp_path / "api", "artifact"))


def test_a_signature_from_a_key_the_api_does_not_hold_is_refused(tmp_path):
    keys(tmp_path)
    rogue = tmp_path / "rogue"
    kr.add_key(rogue, "artifact", "r1", algorithm="ed25519", activate=True)  # same id, different key
    signed = R.sign_artifact(with_approval(**APPROVAL), kr.load_ring_dir(rogue, "artifact"), recompute_digest=True)
    with pytest.raises(ModelLoadError, match="signature invalid"):
        verify(signed, kr.load_ring_dir(tmp_path / "api", "artifact"))


def test_the_signature_algorithm_label_must_match_the_ring(tmp_path):
    keys(tmp_path)
    signed = sign(tmp_path)
    signed["signature"]["alg"] = "HMAC-SHA256"
    with pytest.raises(ModelLoadError, match="algorithm"):
        verify(signed, kr.load_ring_dir(tmp_path / "api", "artifact"))


def test_signing_key_rotation_keeps_earlier_releases_valid_until_the_old_key_is_removed(tmp_path):
    release, api = keys(tmp_path)
    old = sign(tmp_path)
    kr.add_key(release, "artifact", "r2", algorithm="ed25519")
    kr.add_public_key(api, "artifact", "r2", release / "artifact" / "r2.pub")
    kr.activate_key(release, "artifact", "r2")
    new = sign(tmp_path)
    assert new["signature"]["key_id"] == "r2"
    for a in (old, new):
        verify(a, kr.load_ring_dir(api, "artifact"))
    kr.remove_key(api, "artifact", "r1")
    with pytest.raises(ModelLoadError, match="signature invalid"):
        verify(old, kr.load_ring_dir(api, "artifact"))


# ---- what the signer refuses -----------------------------------------------------------------------------------------


def test_signing_needs_a_private_key_ring(tmp_path):
    keys(tmp_path)
    for ring in (kr.load_ring_dir(tmp_path / "api", "artifact"), kr.KeyRing("artifact", [("a", b"x" * 32)], "a")):
        with pytest.raises(R.ReleaseError, match="Ed25519 ring that holds a private key"):
            R.sign_artifact(with_approval(**APPROVAL), ring, recompute_digest=True)


@pytest.mark.parametrize("approval, message", [
    ({"status": "approved", "approved_by": None, "approved_at": None}, "approved_by"),
    ({"status": "approved", "approved_by": "r", "approved_at": ""}, "approved_by"),
    ({"status": "draft"}, "not servable"),
])
def test_signer_refuses_incomplete_approval(tmp_path, approval, message):
    keys(tmp_path)
    with pytest.raises(R.ReleaseError, match=message):
        sign(tmp_path, with_approval(**approval))


def test_signer_refuses_a_stale_digest_unless_told_the_edit_was_intended(tmp_path):
    keys(tmp_path)
    edited = with_approval(**APPROVAL)  # the digest in the file still describes the unapproved content
    ring = kr.load_ring_dir(issuer_dir(tmp_path / "api"), "artifact")
    with pytest.raises(R.ReleaseError, match="digest"):
        R.sign_artifact(edited, ring)
    assert R.sign_artifact(edited, ring, recompute_digest=True)["approval"]["status"] == "approved"


def test_signer_refuses_a_model_that_would_not_load(tmp_path):
    keys(tmp_path)
    broken = with_approval(**APPROVAL)
    broken["coefficients"][0] += 5  # serving math no longer reproduces the golden vectors
    with pytest.raises(R.ReleaseError, match="golden"):
        sign(tmp_path, broken)
    wrong_features = with_approval(**APPROVAL)
    wrong_features["features"] = list(reversed(wrong_features["features"]))
    with pytest.raises(R.ReleaseError):
        sign(tmp_path, wrong_features)


# ---- command line ---------------------------------------------------------------------------------------------------


def test_cli_sign_verify_and_log(tmp_path, capsys):
    release, api = keys(tmp_path)
    src, out, log = tmp_path / "in.json", tmp_path / "out.json", tmp_path / "signed.jsonl"
    src.write_text(json.dumps(with_approval(**APPROVAL)), encoding="utf-8")
    argv = ["sign", "--keys", str(release), "--artifact", str(src), "--out", str(out), "--log", str(log), "--operator", "alice",
            "--recompute-digest"]
    assert R.main(argv) == 0
    assert "status=approved" in capsys.readouterr().out
    assert R.main(["verify", "--keys", str(api), "--artifact", str(out)]) == 0
    assert "valid:" in capsys.readouterr().out
    assert R.main(["verify-log", str(log)]) == 0
    assert chainlog.verify(log) == 1 and "alice" in log.read_text()

    assert R.main([*argv[:2], str(api), *argv[3:]]) == 1  # the API's folder cannot sign
    assert "error" in capsys.readouterr().err
    signed = json.loads(out.read_text())
    signed["coefficients"][0] = 1.0
    out.write_text(json.dumps(signed))
    assert R.main(["verify", "--keys", str(api), "--artifact", str(out)]) == 1
    assert "INVALID" in capsys.readouterr().err


def test_cli_does_not_write_an_artifact_it_could_not_log(tmp_path, capsys):
    release, _ = keys(tmp_path)
    src, out = tmp_path / "in.json", tmp_path / "out.json"
    src.write_text(json.dumps(with_approval(**APPROVAL)), encoding="utf-8")
    code = R.main(["sign", "--keys", str(release), "--artifact", str(src), "--out", str(out), "--log", str(tmp_path / "nope" / "l.jsonl"),
                   "--operator", "alice", "--recompute-digest"])
    assert code == 1 and not out.exists()
