"""Recovery fencing for job claims (Appendix A #41) and the workspace-reset safeguards. Synthetic data only."""

from __future__ import annotations

import dataclasses
import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from homereach.api.auth import decode_claim, encode_claim
from homereach.domain.errors import DomainError
from homereach.persistence import models as M
from homereach.policy import matrix as PM

from .apihelp import JOB_KEY, NOW, TENANT, Env
from .test_scoring import PRED, REG, body, booked

KEY = b"fencing-test-key"


def _claim(epoch: int, key: bytes = KEY) -> PM.JobClaim:
    return PM.sign_claim(PM.JobClaim("j1", "t1", "job.reconcile", NOW + timedelta(minutes=5), epoch=epoch), key)


def test_claim_from_before_the_restore_is_refused_even_if_valid_and_unexpired():
    old = _claim(0)
    assert PM.principal_from_claim(old, KEY, NOW, min_epoch=0).subject == "job:j1"
    with pytest.raises(DomainError, match="recovery epoch"):
        PM.principal_from_claim(old, KEY, NOW, min_epoch=1)
    assert PM.principal_from_claim(_claim(1), KEY, NOW, min_epoch=1).subject == "job:j1"
    assert PM.principal_from_claim(_claim(2), KEY, NOW, min_epoch=1).subject == "job:j1"  # newer epoch is fine


def test_epoch_is_signed_so_it_cannot_be_raised_by_hand():
    forged = dataclasses.replace(_claim(0), epoch=5)  # signature no longer matches
    with pytest.raises(DomainError, match="signature"):
        PM.principal_from_claim(forged, KEY, NOW, min_epoch=1)


def test_epoch_survives_the_wire_and_bad_epochs_are_rejected():
    c = _claim(3)
    assert decode_claim(encode_claim(c)).epoch == 3
    assert PM.principal_from_claim(decode_claim(encode_claim(c)), KEY, NOW, min_epoch=3)
    from homereach.api.auth import _b64  # same encoding as the header

    for bad in (-1, True, "1", 1.5):
        wire = _b64(json.dumps({"job_id": "j1", "tenant_id": "t1", "command": "job.reconcile",
                                "expires_at": c.expires_at.isoformat(), "signature": c.signature, "epoch": bad}).encode())
        with pytest.raises(DomainError):
            decode_claim(wire)


def test_prediction_endpoint_enforces_the_recovery_epoch():
    env = Env(enable_pilot_prediction=True, registry_dir=REG, score_display_mode="shadow", recovery_epoch=1)
    appt = booked(env)

    def hdr(epoch: int) -> dict:
        c = PM.sign_claim(PM.JobClaim("job-1", TENANT, "prediction.internal", NOW + timedelta(hours=1), epoch=epoch), JOB_KEY)
        return {"x-job-claim": encode_claim(c)}

    stale = env.client.post(PRED, json=body(appt["id"]), headers=hdr(0))
    assert stale.status_code == 403 and stale.json()["error"]["code"] == "authorization_denied"
    fresh = env.client.post(PRED, json=body(appt["id"]), headers=hdr(1))
    assert fresh.status_code not in (401, 403), fresh.text


def test_reset_keeps_disclosure_and_score_display_logs_and_audit_chain():
    env = Env()
    env.init()
    with env.session() as s:
        s.add(M.AccessDisclosureLog(id="dl-1", tenant_id="t1", patient_ref="pt-x", disclosed_to="source-ehr",
                                    purpose="treatment", at=NOW, by="worker"))
        s.add(M.ScoreDisplayLog(id="sd-1", tenant_id="t1", score_id="sc-1", referral_id="S-101", viewer="coord-1",
                                model_version="m1", shown_at=NOW))
        s.commit()
        audit_before = s.execute(select(func.count()).select_from(M.AuditEventRow)).scalar_one()
    assert env.call("POST", "/workspace/reset", "admin", json={}).status_code == 200
    with env.session() as s:
        assert s.execute(select(func.count()).select_from(M.AccessDisclosureLog)).scalar_one() == 1
        assert s.execute(select(func.count()).select_from(M.ScoreDisplayLog)).scalar_one() == 1
        assert s.execute(select(func.count()).select_from(M.Referral)).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(M.AuditEventRow)).scalar_one() >= audit_before


def test_reset_is_refused_in_production():
    env = Env()
    env.init()
    env.app.state.settings = dataclasses.replace(env.app.state.settings, env="production")
    r = env.call("POST", "/workspace/reset", "admin", json={})
    assert r.status_code == 403 and "production" in r.json()["error"]["message"]
    with env.session() as s:
        assert s.execute(select(func.count()).select_from(M.Referral)).scalar_one() > 0
