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
from .test_metrics import sample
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
    assert r == {"epoch": 0, "stored": 0, "configured_floor": 0, "behind": False}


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
    assert env.call("GET", "/system/recovery-epoch", "admin").json() == {"epoch": 5, "stored": 0, "configured_floor": 5, "behind": True}
    with env.session() as s:
        assert epoch.effective_epoch(s, 5) == 5 and epoch.effective_epoch(s, 0) == 0  # the floor raises, the stored value never lowers


def test_advancing_after_a_restore_lands_above_the_floor_so_it_actually_fences():
    """Stepping one from a stored value below the floor used to leave the effective epoch at the floor: claims issued at the floor
    epoch stayed valid and the advance fenced nothing."""
    env = Env(recovery_epoch=5)
    env.init()
    assert adv(env, 0).json() == {"epoch": 6, "stored": 6, "configured_floor": 5, "behind": False}
    with env.session() as s:
        assert epoch.effective_epoch(s, 5) == 6
    assert env.call("GET", "/system/recovery-epoch", "admin").json()["behind"] is False


def test_advance_is_one_step_when_nothing_is_behind():
    env = Env()
    env.init()
    assert adv(env, 0).json()["stored"] == 1 and adv(env, 1).json()["stored"] == 2
    with env.session() as s:
        assert epoch.advance_epoch(s, 2, "op", NOW, known=0) == 3  # no floor: exactly one step
        assert epoch.advance_epoch(s, 3, "op", NOW, known=9) == 10  # something known to be higher: one above that


METRICS = "metrics-token-for-tests"


def hit_metrics(env: Env) -> str:
    env.app.state.measurements.refresh(force=True)
    return env.client.get("/metrics", headers={"authorization": f"Bearer {METRICS}"}).text


def test_a_database_below_the_floor_is_reported_everywhere_until_the_epoch_is_advanced():
    env = Env(recovery_epoch=5, metrics_token=METRICS)
    env.init()
    ready = env.client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["checks"]["recovery_epoch"] == "behind"  # still serving: the operator needs the API
    text = hit_metrics(env)
    assert sample(text, "homereach_recovery_epoch_behind") == 1 and sample(text, "homereach_recovery_epoch_stored") == 0
    assert sample(text, "homereach_sli_measured", sli="recovery_epoch_behind") == 1
    assert adv(env, 0).status_code == 200
    assert env.client.get("/readyz").json()["checks"]["recovery_epoch"] == "ok"
    text = hit_metrics(env)
    assert sample(text, "homereach_recovery_epoch_behind") == 0 and sample(text, "homereach_recovery_epoch_stored") == 6


def test_a_restore_under_a_running_instance_is_noticed_without_any_floor_and_the_advance_goes_above_what_was_used():
    env = Env(metrics_token=METRICS)
    env.init()
    for expected in (0, 1, 2):
        assert adv(env, expected).status_code == 200  # the deployment has used epoch 3
    assert env.client.get("/readyz").json()["checks"]["recovery_epoch"] == "ok"
    with env.session() as s:  # the database is replaced by a backup taken when the epoch was 1
        s.get(M.SystemState, epoch.KEY).value = 1
        s.commit()
    assert env.client.get("/readyz").json()["checks"]["recovery_epoch"] == "behind"
    assert env.call("GET", "/system/recovery-epoch", "admin").json()["behind"] is True
    assert sample(hit_metrics(env), "homereach_recovery_epoch_behind") == 1
    assert adv(env, 1).json()["stored"] == 4  # above the 3 that claims may carry, not 2
    assert env.client.get("/readyz").json()["checks"]["recovery_epoch"] == "ok"


def test_a_restart_still_notices_a_restored_epoch_from_the_high_water_file(tmp_path):
    """The file is outside the database, so clearing this process's memory does not forget an epoch the database no longer has."""
    path = tmp_path / "epoch-seen"
    env = Env(epoch_seen_file=str(path), metrics_token=METRICS)
    env.init()
    for expected in (0, 1, 2):
        assert adv(env, expected).status_code == 200
    assert path.read_text(encoding="utf-8").strip() == "3"
    with env.session() as s:
        s.get(M.SystemState, epoch.KEY).value = 1
        s.commit()
    env.app.state.epoch_seen = 0  # the process restarted; only the file remains
    assert env.client.get("/readyz").json()["checks"]["recovery_epoch"] == "behind"
    assert adv(env, 1).json()["stored"] == 4  # one above the 3 the file remembered, not one above the restored 1
    assert env.client.get("/readyz").json()["checks"]["recovery_epoch"] == "ok"
    assert path.read_text(encoding="utf-8").strip() == "4"


def test_a_normal_start_and_normal_advances_are_never_reported_behind():
    env = Env(metrics_token=METRICS)
    env.init()
    assert env.client.get("/readyz").json()["checks"]["recovery_epoch"] == "ok"
    for expected in range(3):
        adv(env, expected)
        assert env.client.get("/readyz").json()["checks"]["recovery_epoch"] == "ok"
    assert sample(hit_metrics(env), "homereach_recovery_epoch_behind") == 0


def test_startup_says_so_when_the_database_is_below_the_floor(caplog):
    import logging

    log = logging.getLogger("homereach")
    log.addHandler(caplog.handler)  # other tests may have set propagate=False for the JSON format
    try:
        Env(recovery_epoch=5)
        assert any("below the configured floor" in r.getMessage() for r in caplog.records)
        caplog.clear()
        Env(recovery_epoch=0)
        assert not any("below the configured floor" in r.getMessage() for r in caplog.records)
    finally:
        log.removeHandler(caplog.handler)


def test_a_claim_issued_at_the_floor_epoch_is_refused_once_the_advance_has_been_made():
    env = Env(enable_pilot_prediction=True, registry_dir=REG, score_display_mode="shadow", recovery_epoch=5)
    appt = booked(env)
    ok = env.client.post(PRED, json=body(appt["id"]), headers=hdr(5))
    assert ok.status_code not in (401, 403), ok.text
    assert adv(env, 0).status_code == 200
    stale = env.client.post(PRED, json=body(appt["id"], travel_minutes=30), headers=hdr(5))
    assert stale.status_code == 403 and stale.json()["error"]["code"] == "authorization_denied"
    fresh = env.client.post(PRED, json=body(appt["id"], travel_minutes=31), headers=hdr(6))
    assert fresh.status_code not in (401, 403), fresh.text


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
