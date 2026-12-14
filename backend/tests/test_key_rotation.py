"""ID-2: what rotation does to everything a key signs, and the rotation drill run end to end through the real app."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.pool import StaticPool

from homereach.api.app import create_app
from homereach.api.auth import HmacIdentity, decode_claim, encode_claim, mint_token
from homereach.api.settings import Settings
from homereach.audit import AuditLog, verify_records
from homereach.domain.errors import DomainError
from homereach.persistence import models as M
from homereach.policy import matrix as PM
from homereach.scoring import artifact as ART
from homereach.security import keyring as kr
from homereach.security.keyring import KeyRing

from .keyfiles import make_key_dir

NOW = datetime(2026, 10, 19, 14, 0, tzinfo=UTC)
K1, K2, K3 = b"1" * 32, b"2" * 32, b"3" * 32


def ring(*ids: str, active: str | None = None, purpose: str = "job") -> KeyRing:
    material = {"a": K1, "b": K2, "c": K3, "legacy": K1}
    return KeyRing(purpose, [(i, material[i]) for i in ids], active or ids[-1])


def claim(key, **kw) -> PM.JobClaim:
    return PM.sign_claim(PM.JobClaim("j1", "t1", "job.reconcile", NOW + timedelta(minutes=5), **kw), key)


# ---- job claims -----------------------------------------------------------------------------------------------------
def test_claims_carry_the_signing_key_id_and_survive_rotation():
    old = claim(ring("a"))
    assert old.kid == "a"
    assert PM.principal_from_claim(old, ring("a", "b", active="a"), NOW).subject == "job:j1"  # new key added, not yet active
    assert PM.principal_from_claim(old, ring("a", "b"), NOW).subject == "job:j1"  # new key active, old still trusted
    assert claim(ring("a", "b")).kid == "b"


def test_a_claim_signed_by_a_removed_key_is_refused():
    old = claim(ring("a"))
    with pytest.raises(DomainError, match="signature invalid"):
        PM.principal_from_claim(old, ring("b"), NOW)


def test_the_key_id_is_signed_so_it_cannot_be_swapped():
    signed = claim(ring("a", "b", active="a"))
    for kid in ("b", "", "zzz"):
        with pytest.raises(DomainError, match="signature invalid"):
            PM.principal_from_claim(replace(signed, kid=kid), ring("a", "b"), NOW)


def test_a_claim_from_a_ring_that_has_not_been_distributed_yet_is_refused():
    """Why the runbook adds the new key everywhere BEFORE activating it."""
    ahead = claim(ring("a", "b"))  # signed with b
    with pytest.raises(DomainError, match="signature invalid"):
        PM.principal_from_claim(ahead, ring("a"), NOW)  # an instance that has not been given b yet


def test_unnamed_claims_still_work_for_the_single_development_key_and_for_a_legacy_key():
    unnamed = claim(K1)
    assert unnamed.kid == ""
    assert PM.principal_from_claim(unnamed, K1, NOW).subject == "job:j1"
    assert PM.principal_from_claim(unnamed, KeyRing("job", [("legacy", K1), ("b", K2)], "b"), NOW).subject == "job:j1"
    with pytest.raises(DomainError):
        PM.principal_from_claim(unnamed, ring("b"), NOW)


def test_claim_wire_form_keeps_the_key_id():
    signed = claim(ring("a", "b"))
    back = decode_claim(encode_claim(signed))
    assert back == signed and PM.principal_from_claim(back, ring("a", "b"), NOW)


@pytest.mark.parametrize("kid", [7, ["a"], "x" * 33])
def test_claim_wire_form_rejects_a_malformed_key_id(kid):
    import base64
    import json

    raw = json.loads(base64.urlsafe_b64decode(encode_claim(claim(ring("a"))) + "=="))
    raw["kid"] = kid
    header = base64.urlsafe_b64encode(json.dumps(raw).encode()).decode().rstrip("=")
    with pytest.raises(DomainError, match="invalid job claim"):
        decode_claim(header)


# ---- audit chain ----------------------------------------------------------------------------------------------------
def log_with(key, n: int, log: AuditLog | None = None) -> AuditLog:
    log = log or AuditLog(key)
    for i in range(n):
        log.append("read", "u1", "t1", f"act{i}", "treatment_coordination", "allow", f"c{i}")
    return log


def rotate(log: AuditLog, key: KeyRing) -> AuditLog:
    """The same history continued under a different ring, as after a restart with new keys."""
    new = AuditLog(key)
    new._records = list(log.records)
    return new


def test_a_chain_stays_valid_across_rotation_and_records_name_their_key():
    log = log_with(ring("a", purpose="audit"), 2)
    log = log_with(None, 2, rotate(log, ring("a", "b", purpose="audit")))
    assert [r.key_id for r in log.records] == ["a", "a", "b", "b"]
    assert log.verify() is None


def test_a_chain_cannot_go_back_to_an_older_key():
    both = [("a", K1), ("b", K2)]
    on_b = log_with(KeyRing("audit", both, "b"), 2)
    forged = AuditLog(KeyRing("audit", both, "a"))  # someone holding the retired key appends after b was in use
    forged._records = list(on_b.records)
    forged.append("read", "u1", "t1", "forged", "treatment_coordination", "allow", "cx")
    assert [x.key_id for x in forged.records] == ["b", "b", "a"]
    assert verify_records(list(forged.records), KeyRing("audit", both, "b")) == 3

def test_tampering_with_the_key_id_breaks_the_chain():
    log = log_with(ring("a", "b", purpose="audit"), 3)
    recs = list(log.records)
    assert verify_records(recs, ring("a", "b", purpose="audit")) is None
    assert verify_records([replace(recs[0], key_id="a"), *recs[1:]], ring("a", "b", purpose="audit")) == 1  # was b
    assert verify_records([replace(recs[0], key_id=""), *recs[1:]], ring("a", "b", purpose="audit")) == 1


def test_a_missing_old_key_fails_closed_at_the_first_record_it_sealed():
    log = log_with(ring("a", purpose="audit"), 2)
    log = log_with(None, 2, rotate(log, ring("a", "b", purpose="audit")))
    assert verify_records(list(log.records), ring("b", purpose="audit")) == 1


def test_history_sealed_by_the_unnamed_key_verifies_after_moving_to_key_files():
    old = log_with(K1, 3)
    assert {r.key_id for r in old.records} == {""}
    carried = KeyRing("audit", [("legacy", K1), ("k1", K2)], "k1")
    assert verify_records(list(old.records), carried) is None
    log = log_with(None, 2, rotate(old, carried))
    assert [r.key_id for r in log.records] == ["", "", "", "k1", "k1"]
    assert log.verify() is None
    assert verify_records(list(old.records), KeyRing("audit", [("k1", K2)], "k1")) == 1  # without the carried key it cannot


def test_unnamed_records_hash_exactly_as_before_key_ids_existed():
    """Existing databases hold records sealed without a key id; their hashes must stay valid."""
    import hashlib
    import hmac
    import json
    from dataclasses import asdict

    rec = log_with(K1, 1).records[0]
    body = asdict(rec)
    stored = body.pop("hash")
    assert "key_id" in body and body.pop("key_id") == ""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()
    assert hmac.new(K1, rec.prev_hash.encode() + canonical, hashlib.sha256).hexdigest() == stored


# ---- artifact signature ---------------------------------------------------------------------------------------------
def test_artifact_signature_is_checked_with_the_key_named_in_the_artifact():
    import json
    from pathlib import Path

    art = json.loads((Path(__file__).resolve().parents[2] / "app/science/artifacts/registry/booking_model.json").read_text(encoding="utf-8"))
    assert art["signature"]["key_id"] == ART.DEV_KEY_ID
    ART.verify(art, ART.DEV_SIGNING_KEY)  # single key: unchanged behaviour
    ART.verify(art, KeyRing("artifact", [(ART.DEV_KEY_ID, ART.DEV_SIGNING_KEY), ("other", K1)], "other"))  # named, verify-only
    with pytest.raises(ART.ModelLoadError, match="signature invalid"):
        ART.verify(art, KeyRing("artifact", [("other", K1)], "other"))  # key id not held
    with pytest.raises(ART.ModelLoadError, match="signature invalid"):
        ART.verify(art, KeyRing("artifact", [(ART.DEV_KEY_ID, K1)], ART.DEV_KEY_ID))  # right id, wrong key


# ---- the drill ------------------------------------------------------------------------------------------------------
AUTH = b"drill-auth-key"


class Deployment:
    """One database, restarted with whatever is in the key directory, like a rolling deploy that has finished."""

    def __init__(self, keys_dir) -> None:
        self.keys_dir = keys_dir
        self.engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.now = NOW
        self.start()

    def start(self) -> None:
        settings = Settings(env="dev", database_url="sqlite+pysqlite://", auth_key=AUTH, key_source="files", keys_dir=str(self.keys_dir))
        self.app = create_app(settings, engine=self.engine, identity=HmacIdentity(AUTH), clock=lambda: self.now)
        self.client = TestClient(self.app, raise_server_exceptions=False)

    def call(self, method, path, sub, roles, **kw):
        token = mint_token(AUTH, sub, "t1", roles)
        return self.client.request(method, f"/api/v1{path}", headers={"authorization": f"Bearer {token}"}, **kw)

    def lease(self) -> str:
        r = self.call("POST", "/offline/leases", "clin-1", ["field_clinician"],
                      json={"device_id": "device-001", "shift_end": (NOW + timedelta(hours=8)).isoformat()})
        assert r.status_code == 201, r.text
        return r.json()["lease_token"]

    def sync_status(self, lease_token: str) -> int:
        r = self.call("POST", "/offline-sync", "clin-1", ["field_clinician"], json={
            "lease_token": lease_token, "device_id": "device-001",
            "events": [{"client_event_id": "evt-in-0001", "action": "check_in", "appointment_id": "apt-missing",
                        "occurred_at": (NOW + timedelta(minutes=10)).isoformat()}]})
        return r.status_code

    def claim(self) -> PM.JobClaim:
        return PM.sign_claim(PM.JobClaim("job-1", "t1", "job.reconcile", NOW + timedelta(hours=1)), self.app.state.keys["job"])

    def claim_ok(self, c: PM.JobClaim) -> bool:
        try:
            PM.principal_from_claim(c, self.app.state.keys["job"], NOW)
            return True
        except DomainError:
            return False

    def audit(self) -> tuple[int | None, list[str | None]]:
        with self.app.state.session_factory() as s:
            ids = [r.key_id for r in s.execute(select(M.AuditEventRow).order_by(M.AuditEventRow.seq)).scalars()]
            return self.app.state.audit_sink.verify(s), ids


def test_rotation_drill(tmp_path):
    make_key_dir(tmp_path, "2026-10-a", purposes=("audit", "lease", "job"))
    d = Deployment(tmp_path)
    assert d.call("POST", "/workspace/initialize", "coord-1", ["coordinator"], json={}).status_code == 200
    lease_a, claim_a = d.lease(), d.claim()
    assert claim_a.kid == "2026-10-a" and d.sync_status(lease_a) == 200
    verified, ids = d.audit()
    assert verified is None and ids and set(ids) == {"2026-10-a"}

    # Step 1: add the new key everywhere, still verify-only. Nothing changes for anyone.
    for p in ("audit", "lease", "job"):
        kr.add_key(tmp_path, p, "2026-10-b")
    d.start()
    assert d.claim().kid == "2026-10-a" and d.sync_status(lease_a) == 200 and d.claim_ok(claim_a)

    # A new instance that is ahead of an old one is the failure the order exists to prevent.
    material = dict(d.app.state.keys["job"].material_for_checks())
    behind = KeyRing("job", [("2026-10-a", material["2026-10-a"])], "2026-10-a")  # an instance that has not been given b yet
    kr.activate_key(tmp_path, "job", "2026-10-b")
    d.start()
    new_claim = d.claim()
    assert new_claim.kid == "2026-10-b"
    with pytest.raises(DomainError):
        PM.principal_from_claim(new_claim, behind, NOW)

    # Step 2: activate everywhere. New things are signed by b; everything signed by a still verifies.
    for p in ("audit", "lease"):
        kr.activate_key(tmp_path, p, "2026-10-b")
    d.start()
    lease_b = d.lease()
    assert d.sync_status(lease_b) == 200 and d.sync_status(lease_a) == 200
    assert d.claim_ok(claim_a) and d.claim_ok(d.claim())
    assert d.call("GET", "/export/downtime-schedule", "clin-1", ["field_clinician"]).status_code in (200, 403)  # more audited traffic
    verified, ids = d.audit()
    assert verified is None and ids[0] == "2026-10-a" and ids[-1] == "2026-10-b"
    assert ids == sorted(ids)  # the chain only ever moved forward

    # Step 3: retire a for the short-lived things. Old leases and claims stop working; the audit chain still verifies.
    for p in ("lease", "job"):
        kr.remove_key(tmp_path, p, "2026-10-a")
    d.start()
    assert d.sync_status(lease_a) == 401 and d.sync_status(lease_b) == 200
    assert not d.claim_ok(claim_a) and d.claim_ok(d.claim())
    assert d.audit()[0] is None

    # The audit ring keeps its old key. Removing it makes the history unverifiable, and verification says so rather than passing.
    kr.remove_key(tmp_path, "audit", "2026-10-a")
    d.start()
    assert d.audit()[0] == 1


def test_a_running_instance_picks_up_a_rotation_without_a_restart(tmp_path):
    make_key_dir(tmp_path, "r-a", purposes=("audit", "lease", "job"))
    d = Deployment(tmp_path)
    assert d.call("POST", "/workspace/initialize", "coord-1", ["coordinator"], json={}).status_code == 200
    lease_a, claim_a = d.lease(), d.claim()
    for p in ("audit", "lease", "job"):
        kr.add_key(tmp_path, p, "r-b", activate=True)
    assert d.app.state.keys.refresh(force=True)  # the periodic check, run now instead of waiting for the interval
    assert d.claim().kid == "r-b" and d.claim_ok(claim_a)
    assert d.sync_status(lease_a) == 200 and d.sync_status(d.lease()) == 200
    verified, ids = d.audit()
    assert verified is None and ids[0] == "r-a" and ids[-1] == "r-b"
    assert d.client.get("/readyz").json()["checks"]["keys"] == "ok"


def test_a_refused_rotation_keeps_serving_and_says_so_on_readyz(tmp_path):
    make_key_dir(tmp_path, "r-a", purposes=("audit", "lease", "job"))
    d = Deployment(tmp_path)
    (tmp_path / "job" / "keyring.json").write_text("{ broken")
    assert not d.app.state.keys.refresh(force=True)
    r = d.client.get("/readyz")
    assert r.status_code == 200 and r.json()["checks"]["keys"] == "stale"  # old keys still work, so keep serving
    assert d.claim_ok(d.claim())
    assert "broken" not in r.text


def test_a_forged_key_id_on_a_stored_audit_record_is_detected(tmp_path):
    make_key_dir(tmp_path, "a", purposes=("audit", "lease", "job"))
    kr.add_key(tmp_path, "audit", "b", activate=True)
    d = Deployment(tmp_path)
    d.call("POST", "/workspace/initialize", "coord-1", ["coordinator"], json={})
    assert d.audit()[0] is None
    with d.app.state.session_factory() as s:
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 1).values(key_id="a"))
        s.commit()
    assert d.audit()[0] == 1


def test_historic_rows_without_a_key_id_still_verify_on_the_database(tmp_path):
    """Rows written before the key_id column existed have NULL there and were sealed by the single unnamed key."""
    from homereach.persistence.audit_sink import SqlAuditSink

    engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    M.Base.metadata.create_all(engine)
    from sqlalchemy.orm import Session

    with Session(engine) as s:
        old = SqlAuditSink(K1)
        for i in range(2):
            old.append(s, kind="read", actor="u", tenant="t1", action=f"a{i}", purpose="audit", result="allow", correlation_id=f"c{i}")
        s.commit()
        assert {r.key_id for r in s.execute(select(M.AuditEventRow)).scalars()} == {None}
        carried = KeyRing("audit", [("legacy", K1), ("k1", K2)], "k1")
        new = SqlAuditSink(carried)
        new.append(s, kind="read", actor="u", tenant="t1", action="a2", purpose="audit", result="allow", correlation_id="c2")
        s.commit()
        assert new.verify(s) is None
        assert [r.key_id for r in s.execute(select(M.AuditEventRow).order_by(M.AuditEventRow.seq)).scalars()] == [None, None, "k1"]
