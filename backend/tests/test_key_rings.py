"""ID-2: key rings, the files provider, the operator tool, and the production refusals that depend on them."""

from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path

import pytest

from homereach.api.settings import KEY_ENV_VARS, Settings
from homereach.security import keyring as kr
from homereach.security.keyring import KeyRing, KeyringError, as_ring

from .keyfiles import EPOCH_SEEN_FILE, key_text, make_key_dir, manifest

K1, K2, K3 = b"1" * 32, b"2" * 32, b"3" * 32


# ---- the ring itself ------------------------------------------------------------------------------------------------
def test_sign_uses_the_active_key_and_verify_uses_the_named_one():
    ring = KeyRing("job", [("a", K1), ("b", K2)], "b")
    kid, sig = ring.sign(b"data")
    assert kid == "b" and ring.verify("b", b"data", sig)
    assert not ring.verify("a", b"data", sig)  # another key's id does not verify it
    assert not ring.verify("b", b"other", sig)
    assert ring.verify("a", b"data", ring.mac("a", b"data"))  # verify-only keys still verify what they signed


def test_unknown_or_missing_key_id_never_verifies():
    ring = KeyRing("job", [("a", K1)], "a")
    sig = ring.mac("a", b"data")
    assert not ring.verify("zzz", b"data", sig)
    assert not ring.verify("", b"data", sig)
    with pytest.raises(KeyringError, match="unknown key id"):
        ring.mac("zzz", b"data")


def test_single_unnamed_key_is_the_development_arrangement():
    ring = as_ring(K1, "audit")
    assert ring.active_id == "" and ring.ids == ("",)
    kid, sig = ring.sign(b"x")
    assert kid == "" and ring.verify("", b"x", sig)
    assert as_ring(ring) is ring


@pytest.mark.parametrize("keys, active, message", [
    ([], "a", "at least one key"),
    ([("a", K1), ("a", K2)], "a", "unique"),
    ([("a", K1)], "b", "not in the ring"),
    ([("bad id", K1)], "bad id", "key id"),
    ([("a" * 33, K1)], "a" * 33, "key id"),
    ([("-a", K1)], "-a", "key id"),
    ([("a", b"")], "a", "empty"),
])
def test_invalid_rings_are_refused(keys, active, message):
    with pytest.raises(KeyringError, match=message):
        KeyRing("job", keys, active)


def test_a_key_named_legacy_takes_over_values_that_carry_no_key_id():
    ring = KeyRing("audit", [("legacy", K1), ("k2", K2)], "k2")
    old = KeyRing.single("audit", K1).mac("", b"sealed before ids existed")
    assert ring.verify("", b"sealed before ids existed", old)
    assert ring.rank("") == 0 < ring.rank("k2")
    assert not KeyRing("audit", [("k2", K2)], "k2").verify("", b"sealed before ids existed", old)


def test_rank_follows_ring_order():
    ring = KeyRing("audit", [("a", K1), ("b", K2), ("c", K3)], "c")
    assert [ring.rank(x) for x in ("a", "b", "c", "nope")] == [0, 1, 2, -1]


# ---- files provider -------------------------------------------------------------------------------------------------
def test_load_a_directory_written_by_the_tool(tmp_path):
    make_key_dir(tmp_path, "2026-10")
    rings = kr.load_rings_dir(tmp_path, kr.PURPOSES)
    assert set(rings) == set(kr.PURPOSES)
    assert all(r.active_id == "2026-10" for r in rings.values())
    keys = [m for r in rings.values() for _, m in r.material_for_checks()]
    assert len(keys) == len(set(keys)) == len(kr.PURPOSES) and all(len(m) == kr.GENERATED_KEY_BYTES for m in keys)


def _break(root: Path, purpose: str, how: str) -> None:
    d = root / purpose
    if how == "no_manifest":
        (d / kr.MANIFEST).unlink()
    elif how == "bad_json":
        (d / kr.MANIFEST).write_text("{nope", encoding="utf-8")
    elif how == "wrong_shape":
        (d / kr.MANIFEST).write_text(json.dumps({"active": 1, "keys": "k1"}), encoding="utf-8")
    elif how == "no_key_file":
        (d / "k1.key").unlink()
    elif how == "not_base64":
        (d / "k1.key").write_text("***not base64***", encoding="ascii")
    elif how == "too_short":
        (d / "k1.key").write_text(base64.b64encode(b"x" * 16).decode(), encoding="ascii")
    elif how == "active_missing":
        (d / kr.MANIFEST).write_text(json.dumps({"active": "k9", "keys": ["k1"]}), encoding="utf-8")
    elif how == "bad_id":
        (d / kr.MANIFEST).write_text(json.dumps({"active": "../k1", "keys": ["../k1"]}), encoding="utf-8")


@pytest.mark.parametrize("how, message", [
    ("no_manifest", "cannot read audit/keyring.json"), ("bad_json", "cannot read audit/keyring.json"),
    ("wrong_shape", "must hold 'active'"), ("no_key_file", "cannot read the key file for 'k1'"),
    ("not_base64", "not valid base64"), ("too_short", "shorter than 32 bytes"),
    ("active_missing", "not in the ring"), ("bad_id", "key id"),
])
def test_broken_directories_fail_with_a_clear_message(tmp_path, how, message):
    make_key_dir(tmp_path)
    _break(tmp_path, "audit", how)
    with pytest.raises(KeyringError, match=message):
        kr.load_ring_dir(tmp_path, "audit")


def test_errors_name_ids_but_never_key_material(tmp_path):
    make_key_dir(tmp_path)
    secret = key_text(tmp_path, "audit", "k1").strip()
    (tmp_path / "audit" / "k1.key").write_text(secret[:-8] + "!!!!!!!!", encoding="ascii")
    with pytest.raises(KeyringError) as e:
        kr.load_ring_dir(tmp_path, "audit")
    assert secret[:20] not in str(e.value)


def test_a_path_in_a_key_id_cannot_escape_the_directory(tmp_path):
    make_key_dir(tmp_path)
    (tmp_path / "audit" / kr.MANIFEST).write_text(json.dumps({"active": "..", "keys": [".."]}), encoding="utf-8")
    with pytest.raises(KeyringError, match="key id"):
        kr.load_ring_dir(tmp_path, "audit")


# ---- operator tool --------------------------------------------------------------------------------------------------
def test_tool_add_activate_remove(tmp_path):
    kr.add_key(tmp_path, "job", "a")
    assert manifest(tmp_path, "job") == {"active": "a", "keys": ["a"]}  # the first key becomes active
    kr.add_key(tmp_path, "job", "b")
    assert manifest(tmp_path, "job") == {"active": "a", "keys": ["a", "b"]}  # later keys are verify-only until activated
    kr.activate_key(tmp_path, "job", "b")
    assert manifest(tmp_path, "job")["active"] == "b"
    with pytest.raises(KeyringError, match="active key"):
        kr.remove_key(tmp_path, "job", "b")
    kr.remove_key(tmp_path, "job", "a")
    assert manifest(tmp_path, "job") == {"active": "b", "keys": ["b"]}
    assert not (tmp_path / "job" / "a.key").exists()


def test_tool_never_reuses_a_key_id_or_activates_a_stranger(tmp_path):
    kr.add_key(tmp_path, "job", "a")
    with pytest.raises(KeyringError, match="already exists"):
        kr.add_key(tmp_path, "job", "a")
    kr.add_key(tmp_path, "job", "b", activate=True)
    kr.remove_key(tmp_path, "job", "a")
    with pytest.raises(KeyringError, match="key ids are never reused|already exists"):
        kr.add_key(tmp_path, "job", "b")
    with pytest.raises(KeyringError, match="not in the ring"):
        kr.activate_key(tmp_path, "job", "a")
    with pytest.raises(KeyringError, match="not in the ring"):
        kr.remove_key(tmp_path, "job", "a")
    with pytest.raises(KeyringError, match="purpose"):
        kr.add_key(tmp_path, "nonsense", "a")
    with pytest.raises(KeyringError, match="key id"):
        kr.add_key(tmp_path, "job", "../escape")


def test_tool_command_line_and_check_output(tmp_path, capsys):
    for args in (["add", str(tmp_path), "audit", "k1"], ["add", str(tmp_path), "audit", "k2", "--activate"]):
        assert kr.main(args) == 0
    assert kr.main(["check", str(tmp_path), "--purpose", "audit"]) == 0
    out = capsys.readouterr().out
    assert "audit: active=k2 keys=k1,k2" in out
    assert key_text(tmp_path, "audit", "k1").strip()[:16] not in out  # ids only, never material
    assert kr.main(["check", str(tmp_path)]) == 1  # the other purposes have no ring yet
    assert "PROBLEM" in capsys.readouterr().out
    assert kr.main(["remove", str(tmp_path), "audit", "k2"]) == 1  # active
    assert "active key" in capsys.readouterr().err


# ---- settings -------------------------------------------------------------------------------------------------------
def files(tmp_path: Path, **changes) -> Settings:
    return Settings(env="dev", key_source="files", keys_dir=str(tmp_path), **changes)


def test_files_source_loads_rings_and_ignores_the_byte_fields(tmp_path):
    make_key_dir(tmp_path)
    s = files(tmp_path, audit_key=b"ignored")
    s.validate_for_production()
    rings = s.load_keyrings()
    assert set(rings) == {"audit", "lease", "job"}  # artifact only when pilot prediction is on
    assert rings["audit"].active_id == "k1"
    assert set(files(tmp_path, enable_pilot_prediction=True).load_keyrings()) == {"audit", "lease", "job", "artifact"}


def test_env_source_gives_single_unnamed_keys():
    rings = Settings(env="dev").load_keyrings()
    assert set(rings) == {"audit", "lease", "job", "artifact"}
    assert all(r.active_id == "" for r in rings.values())


def test_files_source_needs_a_directory_and_valid_rings(tmp_path):
    with pytest.raises(RuntimeError, match="HOMEREACH_KEYS_DIR is required"):
        Settings(env="dev", key_source="files").validate_for_production()
    with pytest.raises(RuntimeError, match="key rings: audit: cannot read"):
        files(tmp_path).validate_for_production()  # fails in every environment, not only production
    make_key_dir(tmp_path, purposes=("audit", "lease", "job"))
    with pytest.raises(RuntimeError, match="artifact"):
        files(tmp_path, enable_pilot_prediction=True).validate_for_production()


def test_unknown_key_source_is_refused():
    with pytest.raises(RuntimeError, match="HOMEREACH_KEY_SOURCE must be one of"):
        Settings(env="dev", key_source="vault").validate_for_production()


def test_key_settings_are_read_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("HOMEREACH_KEY_SOURCE", "files")
    monkeypatch.setenv("HOMEREACH_KEYS_DIR", str(tmp_path))
    s = Settings()
    assert (s.key_source, s.keys_dir) == ("files", str(tmp_path))


ROLE_MAP = '{"coordinators": "coordinator"}'


def prod(tmp_path: Path, **changes) -> Settings:
    base = dict(env="production", database_url="postgresql+psycopg://svc@db.internal/homereach", allowed_origins=(),
                identity="oidc", oidc_issuer="https://idp.example.org", oidc_audience="homereach-api",
                oidc_jwks_url="https://idp.example.org/jwks.json", oidc_role_map=ROLE_MAP,
                key_source="files", keys_dir=str(tmp_path), epoch_seen_file=EPOCH_SEEN_FILE)
    return Settings(**{**base, **changes})


def test_production_accepts_key_rings_from_files(tmp_path, monkeypatch):
    for name in KEY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    make_key_dir(tmp_path, production=True)
    prod(tmp_path).validate_for_production()
    prod(tmp_path, enable_pilot_prediction=True).validate_for_production()


def test_production_refuses_keys_from_the_environment(tmp_path, monkeypatch):
    for name in KEY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    make_key_dir(tmp_path)
    with pytest.raises(RuntimeError, match="HOMEREACH_KEY_SOURCE=files"):
        prod(tmp_path, key_source="env", keys_dir="").validate_for_production()
    for name in KEY_ENV_VARS:
        monkeypatch.setenv(name, "x" * 40)
        with pytest.raises(RuntimeError, match=f"key material must not be in the environment; remove {name}") as e:
            prod(tmp_path).validate_for_production()
        assert "x" * 10 not in str(e.value)  # the variable is named, its value is not echoed
        monkeypatch.delenv(name)


def test_production_refuses_missing_rings_and_says_which(tmp_path, monkeypatch):
    for name in KEY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    make_key_dir(tmp_path)
    shutil.rmtree(tmp_path / "job")
    with pytest.raises(RuntimeError, match="job: cannot read job/keyring.json"):
        prod(tmp_path).validate_for_production()


def test_production_refuses_development_and_reused_keys(tmp_path, monkeypatch):
    for name in KEY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    make_key_dir(tmp_path)
    (tmp_path / "lease" / "k1.key").write_text(key_text(tmp_path, "audit", "k1"), encoding="ascii")
    with pytest.raises(RuntimeError, match="every key in every ring must be different"):
        prod(tmp_path).validate_for_production()
    dev = base64.b64encode(b"dev-only-" + b"x" * 30).decode()
    (tmp_path / "lease" / "k1.key").write_text(dev, encoding="ascii")
    with pytest.raises(RuntimeError, match="development keys are not allowed"):
        prod(tmp_path).validate_for_production()


def test_production_refuses_the_same_key_under_two_ids(tmp_path, monkeypatch):
    for name in KEY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    make_key_dir(tmp_path)
    kr.add_key(tmp_path, "audit", "k2")
    (tmp_path / "audit" / "k2.key").write_text(key_text(tmp_path, "audit", "k1"), encoding="ascii")
    with pytest.raises(RuntimeError, match="must be different"):
        prod(tmp_path).validate_for_production()
