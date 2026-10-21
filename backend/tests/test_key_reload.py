"""ID-2 part 2: public-key rings, the provider contract, and picking up a rotation without a restart."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path

import pytest

from homereach.api.settings import Settings
from homereach.security import keyring as kr
from homereach.security.keyring import BaseRing, Ed25519Ring, KeyRing, KeyringError, KeyStore, LiveRing

from . import ring_contract as contract
from .keyfiles import make_key_dir, manifest

# ---- the provider contract, run against every kind of ring we have --------------------------------------------------


def hmac_ring() -> KeyRing:
    return KeyRing("job", [("a", b"a" * 32), ("b", b"b" * 32)], "b")


def ed_dir(tmp_path: Path) -> Path:
    kr.add_key(tmp_path, "job", "a", algorithm="ed25519")
    kr.add_key(tmp_path, "job", "b", algorithm="ed25519", activate=True)
    return tmp_path


class RemoteRing(BaseRing):
    """Stands in for a managed key service: the process holds no key bytes, only ids and a way to ask the service."""

    algorithm = "remote-test"

    def __init__(self, service: dict[str, bytes], ids: list[str], active: str) -> None:
        super().__init__("job", ids, active)
        self._service = service  # in real life this is a network client

    def material_for_checks(self) -> list[tuple[str, bytes]]:
        return []

    def _sign(self, kid: str, data: bytes) -> str:
        return hmac.new(self._service[kid], data, hashlib.sha256).hexdigest()

    def _verify(self, kid: str, data: bytes, signature: str) -> bool:
        return hmac.compare_digest(self._sign(kid, data), signature)


def test_contract_hmac_ring():
    contract.check_signing_ring(hmac_ring(), "a", "b")


def test_contract_ed25519_signing_ring(tmp_path):
    contract.check_signing_ring(kr.load_ring_dir(ed_dir(tmp_path), "job"), "a", "b")


def test_contract_ed25519_verify_only_ring(tmp_path):
    signer = kr.load_ring_dir(ed_dir(tmp_path), "job")
    verify_dir = tmp_path / "verifier"
    for kid in ("a", "b"):
        kr.add_public_key(verify_dir, "job", kid, tmp_path / "job" / f"{kid}.pub")
    verifier = kr.load_ring_dir(verify_dir, "job")
    assert verifier.private_ids == ()
    contract.check_verify_only_ring(verifier, signer)


def test_contract_a_ring_that_holds_no_key_bytes():
    contract.check_signing_ring(RemoteRing({"a": b"1" * 32, "b": b"2" * 32}, ["a", "b"], "b"), "a", "b")


def test_contract_live_ring_over_each_kind(tmp_path):
    store = KeyStore(lambda: {"job": hmac_ring()})
    contract.check_signing_ring(store["job"], "a", "b")
    store2 = KeyStore(lambda: {"job": kr.load_ring_dir(ed_dir(tmp_path), "job")})
    contract.check_signing_ring(store2["job"], "a", "b")


# ---- Ed25519 rings --------------------------------------------------------------------------------------------------


def test_a_verify_only_ring_cannot_sign_so_a_service_holding_it_cannot_forge(tmp_path):
    ed_dir(tmp_path)
    public_only = tmp_path / "api"
    kr.add_public_key(public_only, "job", "b", tmp_path / "job" / "b.pub")
    ring = kr.load_ring_dir(public_only, "job")
    assert isinstance(ring, Ed25519Ring) and not ring.can_sign
    assert not list(public_only.rglob("*.key")), "only public material was copied"
    with pytest.raises(KeyringError, match="verify but not sign"):
        ring.sign(b"x")


def test_a_public_key_that_does_not_match_the_private_key_is_refused(tmp_path):
    ed_dir(tmp_path)
    (tmp_path / "job" / "a.pub").write_text((tmp_path / "job" / "b.pub").read_text())
    with pytest.raises(KeyringError, match="does not belong"):
        kr.load_ring_dir(tmp_path, "job")


def test_ed25519_keys_must_be_exactly_32_bytes(tmp_path):
    ed_dir(tmp_path)
    (tmp_path / "job" / "a.key").write_text(base64.b64encode(b"x" * 40).decode())
    with pytest.raises(KeyringError, match="exactly 32"):
        kr.load_ring_dir(tmp_path, "job")


def test_the_active_key_must_have_a_private_part_in_an_ed25519_ring(tmp_path):
    ed_dir(tmp_path)
    (tmp_path / "job" / "b.key").unlink()
    with pytest.raises(KeyringError, match="cannot sign"):
        kr.load_ring_dir(tmp_path, "job")


def test_an_ed25519_ring_has_no_shared_secret_mac(tmp_path):
    ring = kr.load_ring_dir(ed_dir(tmp_path), "job")
    with pytest.raises(KeyringError):
        ring.mac("a", b"x")


def test_one_ring_never_mixes_algorithms(tmp_path):
    kr.add_key(tmp_path, "job", "a")
    with pytest.raises(KeyringError, match="cannot also hold"):
        kr.add_key(tmp_path, "job", "b", algorithm="ed25519")


def test_a_ring_of_public_keys_alone_is_verify_only_and_cannot_be_activated(tmp_path):
    ed_dir(tmp_path)
    out = tmp_path / "v"
    kr.add_public_key(out, "job", "a", tmp_path / "job" / "a.pub")
    assert manifest(out, "job")["active"] is None
    with pytest.raises(KeyringError, match="no private key"):
        kr.activate_key(out, "job", "a")
    assert "signing=no" in kr.describe(out, ("job",))[0]


def test_cli_adds_an_ed25519_key_and_a_public_copy(tmp_path, capsys):
    assert kr.main(["add", str(tmp_path), "job", "k1", "--algorithm", "ed25519"]) == 0
    assert kr.main(["add-public", str(tmp_path / "v"), "job", "k1", str(tmp_path / "job" / "k1.pub")]) == 0
    assert kr.main(["check", str(tmp_path / "v"), "--purpose", "job"]) == 0
    out = capsys.readouterr().out
    assert "algorithm=ed25519 signing=no" in out
    assert "k1.key" not in out


def test_hmac_manifests_are_unchanged(tmp_path):
    make_key_dir(tmp_path, "k1", purposes=("audit",))
    assert manifest(tmp_path, "audit") == {"active": "k1", "keys": ["k1"]}


# ---- reload ---------------------------------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float = 10.0) -> None:
        self.t += seconds


def store_for(root: Path, purposes=("audit", "job"), clock: Clock | None = None) -> tuple[KeyStore, Clock]:
    clock = clock or Clock()
    store = KeyStore(lambda: kr.load_rings_dir(root, purposes), lambda: kr.dir_fingerprint(root, purposes), min_interval=5.0, clock=clock)
    return store, clock


def test_a_rotation_is_picked_up_without_a_restart(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "job"))
    store, clock = store_for(tmp_path)
    job = store["job"]  # a holder keeps this one object for the life of the process
    assert job.active_id == "a"
    kr.add_key(tmp_path, "job", "b")
    clock.advance()
    assert job.ids == ("a", "b") and job.active_id == "a"  # added, still verify-only
    kr.activate_key(tmp_path, "job", "b")
    clock.advance()
    assert job.active_id == "b" and store.generation == 2
    kid, sig = job.sign(b"x")
    assert kid == "b" and job.verify("a", b"x", job.sign(b"x")[1]) is False  # a's signature is not b's
    assert isinstance(job, LiveRing)


def test_the_files_are_not_looked_at_more_often_than_the_interval(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "job"))
    store, clock = store_for(tmp_path)
    kr.add_key(tmp_path, "job", "b", activate=True)
    assert store["job"].active_id == "a"  # inside the interval: no check yet
    clock.advance()
    assert store["job"].active_id == "b"


def test_an_unchanged_folder_is_not_reloaded(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "job"))
    calls = []
    clock = Clock()
    store = KeyStore(lambda: calls.append(1) or kr.load_rings_dir(tmp_path, ("audit", "job")),
                     lambda: kr.dir_fingerprint(tmp_path, ("audit", "job")), min_interval=5.0, clock=clock)
    for _ in range(3):
        clock.advance()
        store["job"].active_id  # noqa: B018
    assert len(calls) == 1 and store.generation == 0


def test_a_bad_reload_is_refused_and_the_previous_keys_keep_working(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "job"))
    store, clock = store_for(tmp_path)
    ring = store["job"]
    _, sig = ring.sign(b"x")
    (tmp_path / "job" / "keyring.json").write_text("{ not json")
    clock.advance()
    assert ring.verify("a", b"x", sig) and ring.active_id == "a"
    assert store.last_error and "cannot read" in store.last_error and store.generation == 0
    assert "a" * 5 not in store.last_error
    # fixing the files recovers on the next check, and the error clears
    (tmp_path / "job" / "keyring.json").write_text(json.dumps({"active": "a", "keys": ["a"]}))
    clock.advance()
    assert ring.active_id == "a" and store.last_error is None and store.generation == 1


def test_a_missing_key_file_in_a_reload_is_refused(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "job"))
    store, clock = store_for(tmp_path)
    kr.add_key(tmp_path, "job", "b", activate=True)
    (tmp_path / "job" / "b.key").unlink()
    clock.advance()
    assert store["job"].active_id == "a" and store.last_error


def test_the_audit_ring_can_never_drop_a_key_by_reload(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "job"))
    kr.add_key(tmp_path, "audit", "b", activate=True)
    store, clock = store_for(tmp_path)
    kr.remove_key(tmp_path, "audit", "a")
    clock.advance()
    assert store["audit"].ids == ("a", "b")
    assert store.last_error and "cannot drop keys" in store.last_error


def test_a_short_lived_ring_can_drop_a_retired_key_by_reload(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "job"))
    kr.add_key(tmp_path, "job", "b", activate=True)
    store, clock = store_for(tmp_path)
    _, sig = store["job"].sign(b"x")
    kr.remove_key(tmp_path, "job", "a")
    clock.advance()
    assert store["job"].ids == ("b",) and store.last_error is None
    assert not store["job"].verify("a", b"x", sig)


def test_a_reload_cannot_change_a_rings_algorithm_or_the_set_of_rings(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "job"))
    store, clock = store_for(tmp_path)
    for f in (tmp_path / "job").iterdir():
        f.unlink()
    kr.add_key(tmp_path, "job", "e1", algorithm="ed25519")
    clock.advance()
    assert store["job"].algorithm == "hmac-sha256" and "algorithm" in (store.last_error or "")

    store3 = KeyStore(lambda: kr.load_rings_dir(tmp_path, ("job",)))
    assert store3.purposes() == ["job"]
    with pytest.raises(KeyError):
        store3["audit"]


def test_production_rules_are_applied_to_a_reload_not_just_to_startup(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "lease", "job"), production=True)
    s = Settings(env="production", key_source="files", keys_dir=str(tmp_path), key_reload_seconds=5)
    store = s.key_store()
    # a key that is only a development placeholder, or one reused across purposes, never goes live
    dev = base64.b64encode(b"dev-only-" + b"x" * 40).decode()
    (tmp_path / "lease" / "b.key").write_text(dev)
    (tmp_path / "lease" / "keyring.json").write_text(json.dumps({"active": "b", "keys": ["a", "b"]}))
    assert store.refresh(force=True) is False
    assert store.last_error and "development keys" in store.last_error
    assert store["lease"].active_id == "a"
    (tmp_path / "lease" / "b.key").write_text((tmp_path / "audit" / "a.key").read_text())
    assert store.refresh(force=True) is False and "different" in (store.last_error or "")


def test_a_reload_that_hands_the_api_a_signing_job_key_is_refused(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "lease", "job"), production=True)
    store = Settings(env="production", key_source="files", keys_dir=str(tmp_path), key_reload_seconds=5).key_store()
    issuer = tmp_path.parent / (tmp_path.name + "-issuer")
    for f in ("a.key", "a.pub", "keyring.json"):
        (tmp_path / "job" / f).write_text((issuer / "job" / f).read_text())  # the private key lands on the API by mistake
    assert store.refresh(force=True) is False and "cannot sign" in (store.last_error or "")
    assert not store["job"].can_sign

def test_reloading_can_be_turned_off(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "lease", "job"))
    store = Settings(env="dev", key_source="files", keys_dir=str(tmp_path), key_reload_seconds=0).key_store()
    kr.add_key(tmp_path, "job", "b", activate=True)
    assert store["job"].active_id == "a" and store.refresh() is False


def test_negative_reload_interval_is_refused_in_production(tmp_path):
    s = Settings(env="production", key_source="files", keys_dir=str(tmp_path), key_reload_seconds=-1)
    with pytest.raises(RuntimeError, match="key_reload_seconds"):
        s.validate_for_production()
