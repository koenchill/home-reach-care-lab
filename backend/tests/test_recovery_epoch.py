"""Recovery epoch stored in the database: advancing it fences old job claims on every instance (Appendix A #41)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from homereach.api.auth import encode_claim
from homereach.integration.fakes import FakeSource
from homereach.integration.jobs import run_ingest
from homereach.persistence import epoch
from homereach.persistence import models as M
from homereach.policy import matrix as PM

from .apihelp import JOB_KEY, NOW, TENANT, Env
from .test_integration import JOB_KEY as WORKER_KEY  # worker tests sign with their own key
from .test_integration import TEAM, jc
from .test_scoring import PRED, REG, body, booked


def adv(env: Env, expected: int, who: str = "admin"):
    return env.call("POST", "/system/recovery-epoch/advance", who, json={"expected_epoch": expected, "rationale": "restore drill"})


def hdr(epoch_value: int) -> dict:
    c = PM.sign_claim(PM.JobClaim("job-1", TENANT, "prediction.internal", NOW + timedelta(hours=1), epoch=epoch_value), JOB_KEY)
    return {"x-job-claim": encode_claim(c)}


def test_only_platform_admin_reads_or_advances_and_it_starts_at_zero():
    env = Env()
    env.init()
    assert env.call("GET", "/system/recovery-epoch", "coord").status_code == 403
    assert adv(env, 0, "coord").status_code == 403
    r = env.call("GET", "/system/recovery-epoch", "admin").json()
    assert r == {"epoch": 0, "stored": 0, "configured_floor": 0}


def test_advance_is_one_step_audited_and_guards_against_double_advance():
    env = Env()
    env.init()
    assert adv(env, 0).json()["epoch"] == 1
    stale = adv(env, 0)  # a retry or a second operator working from old information
    assert stale.status_code == 409 and stale.json()["error"]["details"]["current_epoch"] == 1
    assert env.call("GET", "/system/recovery-epoch", "admin").json()["stored"] == 1
    with env.session() as s:
        rows = s.execute(select(M.AuditEventRow).where(M.AuditEventRow.action == "admin.recovery_epoch_advance")).scalars().all()
        assert any(r.result.startswith("allow") for r in rows)
        assert epoch.stored_epoch(s) == 1


def test_configured_floor_can_raise_but_never_lower_the_effective_epoch():
    env = Env(recovery_epoch=5)
    env.init()
    assert env.call("GET", "/system/recovery-epoch", "admin").json() == {"epoch": 5, "stored": 0, "configured_floor": 5}
    assert adv(env, 0).json() == {"epoch": 5, "stored": 1, "configured_floor": 5}  # floor still dominates
    with env.session() as s:
        assert epoch.effective_epoch(s, 5) == 5 and epoch.effective_epoch(s, 0) == 1


def test_advancing_in_the_database_fences_prediction_claims_without_any_setting_change():
    env = Env(enable_pilot_prediction=True, registry_dir=REG, score_display_mode="shadow")
    appt = booked(env)
    before = env.client.post(PRED, json=body(appt["id"]), headers=hdr(0))
    assert before.status_code not in (401, 403), before.text
    assert adv(env, 0).status_code == 200  # the "restore"
    stale = env.client.post(PRED, json=body(appt["id"], travel_minutes=30), headers=hdr(0))
    assert stale.status_code == 403 and stale.json()["error"]["code"] == "authorization_denied"
    fresh = env.client.post(PRED, json=body(appt["id"], travel_minutes=31), headers=hdr(1))
    assert fresh.status_code not in (401, 403), fresh.text


def test_advancing_in_the_database_fences_worker_jobs_too():
    env = Env()
    env.init()
    ctx = jc(env)

    def claim(epoch_value: int) -> PM.JobClaim:
        return PM.sign_claim(PM.JobClaim("job-1", "t1", "job.ingest_source_event", NOW + timedelta(hours=1),
                                         epoch=epoch_value), WORKER_KEY)

    run_ingest(ctx, claim(0), FakeSource(), TEAM)  # allowed before the restore
    assert adv(env, 0).status_code == 200
    import pytest

    from homereach.domain.errors import DomainError

    with pytest.raises(DomainError, match="recovery epoch"):
        run_ingest(ctx, claim(0), FakeSource(), TEAM)
    run_ingest(ctx, claim(1), FakeSource(), TEAM)
