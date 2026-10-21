"""ID-3: job claims are made by an issuer that holds a private key; the API and workers hold public keys only."""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from pathlib import Path

import pytest

from homereach.api.auth import decode_claim, encode_claim
from homereach.domain.errors import DomainError
from homereach.policy import matrix as PM
from homereach.scoring.artifact import DEV_KEY_ID, DEV_SIGNING_KEY
from homereach.security import claims as C
from homereach.security import keyring as kr
from homereach.security.keyring import KeyRing, KeyringError

from .apihelp import NOW, TENANT, Env
from .keyfiles import issuer_dir, make_key_dir, write_ring
from .test_scoring import PRED, REG, body, booked


def split(tmp_path: Path) -> tuple[Path, Path]:
    """(issuer folder, API folder). The API folder has the public key only."""
    api = make_key_dir(tmp_path / "api", "k1", purposes=("job",), production=True)
    return issuer_dir(api), api


def issue(issuer: Path, **over):
    ring = kr.load_ring_dir(issuer, "job")
    args = dict(job_id="job-1", tenant=TENANT, command="job.reconcile", ttl=timedelta(minutes=30), epoch=0, now=NOW)
    return C.issue_claim(ring, **{**args, **over})


def api_ring(api: Path):
    return kr.load_ring_dir(api, "job")


# ---- the property ID-3 exists for -----------------------------------------------------------------------------------


def test_an_issued_claim_is_accepted_by_a_ring_that_cannot_sign(tmp_path):
    issuer, api = split(tmp_path)
    ring = api_ring(api)
    assert not ring.can_sign and not any(api.rglob("*.key"))
    principal = PM.principal_from_claim(issue(issuer), ring, NOW)
    assert principal.subject == "job:job-1" and principal.job_commands == frozenset({"job.reconcile"})


def test_holding_only_the_api_keys_is_not_enough_to_make_a_claim(tmp_path):
    issuer, api = split(tmp_path)
    ring = api_ring(api)
    with pytest.raises(KeyringError):
        PM.sign_claim(PM.JobClaim("job-1", TENANT, "job.purge", NOW + timedelta(hours=1)), ring)
    with pytest.raises(C.ClaimIssueError):
        C.issue_claim(ring, job_id="j", tenant=TENANT, command="job.purge", ttl=timedelta(minutes=5), epoch=0, now=NOW)

    # Forgery attempts with everything the API holds: its public key as if it were a shared secret, and a self-chosen key id.
    public = base64.b64decode((api / "job" / "k1.pub").read_text())
    for forged_key in (public, public.hex().encode(), b"k1" * 16):
        forged = PM.sign_claim(PM.JobClaim("job-1", TENANT, "job.purge", NOW + timedelta(hours=1)), KeyRing.single("job", forged_key))
        forged = PM.JobClaim(forged.job_id, forged.tenant_id, forged.command, forged.expires_at, forged.signature, 0, "k1")
        with pytest.raises(DomainError):
            PM.principal_from_claim(forged, ring, NOW)


def test_a_claim_cannot_be_altered_after_issue(tmp_path):
    issuer, api = split(tmp_path)
    good = issue(issuer)
    for change in ({"command": "job.purge"}, {"tenant_id": "t2"}, {"job_id": "other"}, {"expires_at": NOW + timedelta(days=9)}, {"epoch": 5}):
        fields = {**good.__dict__, **change}
        with pytest.raises(DomainError):
            PM.principal_from_claim(PM.JobClaim(**fields), api_ring(api), NOW)


def test_a_second_issuer_key_not_known_to_the_api_is_refused(tmp_path):
    _, api = split(tmp_path)
    rogue = tmp_path / "rogue"
    kr.add_key(rogue, "job", "k1", algorithm="ed25519")  # same id, different key
    with pytest.raises(DomainError):
        PM.principal_from_claim(issue(rogue), api_ring(api), NOW)


def test_rotating_the_issuer_key_without_restarting_anything_is_add_then_activate(tmp_path):
    issuer, api = split(tmp_path)
    old = issue(issuer)
    kr.add_key(issuer, "job", "k2", algorithm="ed25519")
    assert issue(issuer).kid == "k1"  # not active yet
    kr.add_public_key(api, "job", "k2", issuer / "job" / "k2.pub")  # the API learns the public key first
    kr.activate_key(issuer, "job", "k2")
    new = issue(issuer)
    assert new.kid == "k2"
    for claim in (old, new):
        PM.principal_from_claim(claim, api_ring(api), NOW)
    kr.remove_key(api, "job", "k1")
    with pytest.raises(DomainError):
        PM.principal_from_claim(old, api_ring(api), NOW)  # retired


# ---- issuing rules --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("over, message", [
    ({"command": "referral.read"}, "machine-only"),
    ({"command": "job.nonexistent"}, "machine-only"),
    ({"ttl": timedelta(hours=2)}, "at most"),
    ({"ttl": timedelta(0)}, "at most"),
    ({"tenant": "t 1; drop"}, "tenant"),
    ({"job_id": ""}, "job id"),
    ({"epoch": -1}, "epoch"),
])
def test_issue_refuses_bad_requests(tmp_path, over, message):
    issuer, _ = split(tmp_path)
    with pytest.raises(C.ClaimIssueError, match=message):
        issue(issuer, **over)


def test_issue_refuses_a_shared_secret_ring(tmp_path):
    make_key_dir(tmp_path, purposes=("job",))
    with pytest.raises(C.ClaimIssueError, match="Ed25519"):
        C.issue_claim(kr.load_ring_dir(tmp_path, "job"), job_id="j", tenant=TENANT, command="job.reconcile",
                      ttl=timedelta(minutes=5), epoch=0, now=NOW)


# ---- issuance log ---------------------------------------------------------------------------------------------------


def test_issuance_is_logged_in_a_chain_that_shows_tampering(tmp_path):
    issuer, _ = split(tmp_path)
    log = tmp_path / "issued.jsonl"
    for n in range(3):
        C.log_issue(log, issue(issuer, job_id=f"job-{n}"), "alice", NOW)
    assert C.verify_log(log) == 3
    assert "signature" not in log.read_text() and "job-2" in log.read_text()

    lines = log.read_text().splitlines()
    log.write_text("\n".join([lines[0], lines[2]]) + "\n")  # an entry removed
    with pytest.raises(C.ClaimIssueError, match="record 2"):
        C.verify_log(log)
    rec = json.loads(lines[1])
    rec["command"] = "job.purge"
    log.write_text("\n".join([lines[0], json.dumps(rec), lines[2]]) + "\n")  # an entry edited
    with pytest.raises(C.ClaimIssueError, match="record 2"):
        C.verify_log(log)
    log.write_text("\n".join(lines[:2]) + "\n")  # truncation at the end is not visible to the chain alone...
    assert C.verify_log(log) == 2  # ...which is why the log is shipped off the issuer (docs/runbooks/key-rotation.md)


# ---- command line, end to end ---------------------------------------------------------------------------------------


def test_cli_issue_then_verify_then_verify_log(tmp_path, capsys):
    issuer, api = split(tmp_path)
    log = tmp_path / "issued.jsonl"
    argv = ["issue", "--keys", str(issuer), "--log", str(log), "--operator", "alice", "--job-id", "nightly-1", "--tenant", TENANT,
            "--command", "job.reconcile", "--ttl-minutes", "10", "--epoch", "0"]
    assert C.main(argv) == 0
    header = capsys.readouterr().out.strip()
    assert decode_claim(header).kid == "k1"
    assert C.main(["verify", "--keys", str(api), "--claim", header]) == 0
    assert "valid: job:nightly-1" in capsys.readouterr().out
    assert C.main(["verify", "--keys", str(api), "--claim", header, "--epoch", "3"]) == 1  # a restore advanced the epoch
    assert "INVALID" in capsys.readouterr().err
    assert C.main(["verify-log", str(log)]) == 0
    # the API's folder cannot issue
    assert C.main([*argv[:2], str(api), *argv[3:]]) == 1
    assert "error" in capsys.readouterr().err


def test_cli_logs_before_it_hands_out_the_claim(tmp_path, capsys):
    issuer, _ = split(tmp_path)
    log = tmp_path / "no-such-dir" / "issued.jsonl"
    argv = ["issue", "--keys", str(issuer), "--log", str(log), "--operator", "alice", "--job-id", "j", "--tenant", TENANT,
            "--command", "job.reconcile", "--ttl-minutes", "10", "--epoch", "0"]
    assert C.main(argv) == 1
    assert capsys.readouterr().out == ""  # no claim was printed, because it could not be recorded


# ---- through the real endpoint --------------------------------------------------------------------------------------


def test_the_scoring_endpoint_accepts_issued_claims_and_refuses_forged_ones(tmp_path):
    issuer, api = split(tmp_path / "keys")
    make_key_dir(api, "k1", purposes=("audit", "lease"))
    write_ring(api, "artifact", DEV_KEY_ID, DEV_SIGNING_KEY)
    env = Env(enable_pilot_prediction=True, registry_dir=REG, score_display_mode="display", key_source="files", keys_dir=str(api))
    appt = booked(env)
    assert not env.app.state.keys["job"].can_sign

    def call(claim) -> int:
        return env.client.post(PRED, json=body(appt["id"]), headers={"x-job-claim": encode_claim(claim)}).status_code

    assert call(issue(issuer, command="prediction.internal", now=NOW)) == 201
    assert call(issue(issuer, command="job.reconcile", now=NOW)) == 403  # a valid claim for another command
    forged = PM.sign_claim(PM.JobClaim("job-1", TENANT, "prediction.internal", NOW + timedelta(hours=1)), KeyRing.single("job", b"x" * 32))
    assert call(PM.JobClaim(**{**forged.__dict__, "kid": "k1"})) == 403
