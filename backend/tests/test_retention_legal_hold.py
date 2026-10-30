"""Retention purge and legal holds (Appendix A #24). Synthetic data only; periods here are test values, not policy."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from homereach.domain.errors import DomainError
from homereach.integration.jobs import run_retention
from homereach.persistence import models as M
from homereach.policy import matrix as PM
from homereach.retention.purge import RetentionPolicy, run_purge

from .apihelp import NOW, TENANT, Env
from .test_integration import JOB_KEY as WORKER_KEY
from .test_integration import jc
from .test_scoring import make_env, predict

LATER = NOW + timedelta(days=400)


def count(env: Env, model) -> int:
    with env.session() as s:
        return s.execute(select(func.count()).select_from(model)).scalar_one()


def close_old(env: Env, rid: str, age_days: int = 365) -> None:
    """Force a referral into `closed`, long ago, with any appointment completed (test shortcut, not a workflow)."""
    with env.session() as s:
        ref = s.get(M.Referral, rid)
        ref.state, ref.state_entered_at = "closed", NOW - timedelta(days=age_days)
        for a in s.execute(select(M.Appointment).where(M.Appointment.referral_id == rid)).scalars():
            a.state = "completed"
        s.commit()


def purge(env: Env, policy: RetentionPolicy, dry_run: bool = True, now=NOW):
    with env.session() as s:
        rep = run_purge(s, TENANT, policy, now, dry_run=dry_run)
        s.commit()
    return rep


def hold(env: Env, kind: str, ref: str | None = None, who: str = "priv"):
    body = {"scope_kind": kind, "matter_ref": "MATTER-001", "rationale": "preserve records"}
    if ref:
        body["scope_ref"] = ref
    return env.call("POST", "/legal-holds", who, json=body)


@pytest.fixture
def env() -> Env:
    e = Env()
    e.init()
    return e


# ---- policy ----------------------------------------------------------------------------------------------------
def test_policy_has_no_defaults_and_rejects_bad_values():
    assert RetentionPolicy().days == {}
    assert RetentionPolicy.from_env_value(None).days == {} and RetentionPolicy.from_env_value("").days == {}
    assert RetentionPolicy.from_env_value('{"outbox_event": 30}').days == {"outbox_event": 30}
    for bad in ('{"audit_event": 30}', '{"outbox_event": 0}', '{"outbox_event": true}', '{"outbox_event": 1.5}', "[1]"):
        with pytest.raises(ValueError):
            RetentionPolicy.from_env_value(bad)
    assert RetentionPolicy({"closed_referral": 2192}).days["closed_referral"] == 2192
    with pytest.raises(ValueError, match="H0.2"):
        RetentionPolicy.from_env_value('{"closed_referral": 2193}')


def test_an_unset_period_setting_uses_the_working_periods(monkeypatch: pytest.MonkeyPatch):
    from homereach.api.settings import Settings
    from homereach.retention.purge import SIX_YEARS_DAYS, STANDARD_DAYS, standard_env_value

    monkeypatch.delenv("HOMEREACH_RETENTION_DAYS", raising=False)
    assert Settings().retention_days == standard_env_value()
    assert RetentionPolicy.from_env_value(Settings().retention_days).days == STANDARD_DAYS
    assert STANDARD_DAYS["closed_referral"] == SIX_YEARS_DAYS == 6 * 365 + 2
    assert STANDARD_DAYS["idempotency_receipt"] == 30 and STANDARD_DAYS["outbox_event"] == 90
    monkeypatch.setenv("HOMEREACH_RETENTION_DAYS", "")
    assert Settings().retention_days == ""


def test_unconfigured_classes_are_skipped_and_nothing_is_touched(env):
    close_old(env, "S-101")
    before = count(env, M.Referral)
    rep = purge(env, RetentionPolicy(), dry_run=False, now=LATER)
    assert rep.counts == {} and set(rep.skipped.values()) == {"no_period_configured"}
    assert count(env, M.Referral) == before


# ---- closed-referral purge --------------------------------------------------------------------------------------
def seeded_with_booking_and_score():
    e = make_env(display="shadow")
    e.init()
    e.add_ready_referral("S-900")
    slot = e.first_slot("S-900", "C-1")
    appt = e.book("S-900", slot).json()["appointment"]
    assert predict(e, appt["id"]).status_code == 201
    with e.session() as s:  # a record that must survive: who saw which score
        s.add(M.ScoreDisplayLog(id="sd-keep", tenant_id=TENANT, score_id="x", referral_id="S-900", viewer="coord-1",
                                model_version="m", shown_at=NOW))
        s.add(M.AccessDisclosureLog(id="dl-keep", tenant_id=TENANT, patient_ref="pt-S-900", disclosed_to="source",
                                    purpose="treatment", at=NOW, by="worker"))
        s.commit()
    return e, appt


def test_dry_run_counts_but_changes_nothing_then_execute_removes_the_whole_aggregate():
    e, appt = seeded_with_booking_and_score()
    close_old(e, "S-900")
    policy = RetentionPolicy({"closed_referral": 30})
    snapshot = {m: count(e, m) for m in (M.Referral, M.Appointment, M.Verification, M.ScoreInstance, M.StateEventRow)}
    audit_before = count(e, M.AuditEventRow)

    dry = purge(e, policy, dry_run=True, now=NOW)
    assert dry.counts["closed_referral"] == 1 and dry.dry_run
    assert {m: count(e, m) for m in snapshot} == snapshot

    done = purge(e, policy, dry_run=False, now=NOW)
    assert done.counts["closed_referral"] == 1
    with e.session() as s:
        assert s.get(M.Referral, "S-900") is None and s.get(M.Appointment, appt["id"]) is None
        assert s.execute(select(func.count()).select_from(M.Verification).where(M.Verification.referral_id == "S-900")).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(M.ScoreInstance)).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(M.StateEventRow).where(
            M.StateEventRow.entity_id.in_(["S-900", appt["id"]]))).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(M.PatientIdentity).where(
            M.PatientIdentity.patient_ref == "pt-S-900")).scalar_one() == 0
        # untouched: other referrals, and the records about who saw or received what
        assert s.get(M.Referral, "S-101") is not None
        assert s.get(M.ScoreDisplayLog, "sd-keep") is not None and s.get(M.AccessDisclosureLog, "dl-keep") is not None
        assert s.execute(select(func.count()).select_from(M.AuditEventRow)).scalar_one() >= audit_before


def test_recent_open_and_active_referrals_are_kept(env):
    close_old(env, "S-101", age_days=5)  # closed, but not old enough
    rep = purge(env, RetentionPolicy({"closed_referral": 30}), dry_run=False, now=NOW)
    assert rep.counts["closed_referral"] == 0
    with env.session() as s:
        assert s.get(M.Referral, "S-101") is not None and s.get(M.Referral, "S-102") is not None


def test_active_appointment_blocks_the_purge_of_a_closed_referral(env):
    slot = env.first_slot("S-101", "C-1")
    assert env.book("S-101", slot).status_code == 202
    with env.session() as s:
        ref = s.get(M.Referral, "S-101")
        ref.state, ref.state_entered_at = "closed", NOW - timedelta(days=365)  # inconsistent on purpose
        s.commit()
    rep = purge(env, RetentionPolicy({"closed_referral": 30}), dry_run=False)
    assert rep.counts["closed_referral"] == 0 and rep.blocked["active_appointment"] == 1


def test_research_records_block_the_purge(env):
    close_old(env, "S-101")
    with env.session() as s:
        s.add(M.ExperimentDef(id="ex1", tenant_id=TENANT, title="study", status="stopped", arms=[], holdout_fraction=0.1,
                              salt="s", primary_metric="rate", baseline_rate=0.2, min_detectable_effect=0.05, alpha=0.05,
                              power=0.8, required_per_arm=100, created_by="sci-1", created_at=NOW))
        s.flush()
        s.add(M.ExperimentAssignment(id="as1", tenant_id=TENANT, experiment_id="ex1", unit_id="S-101", arm="usual", bucket=1,
                                     assigned_at=NOW))
        s.commit()
    rep = purge(env, RetentionPolicy({"closed_referral": 30}), dry_run=False)
    assert rep.counts["closed_referral"] == 0 and rep.blocked["research_records"] == 1
    with env.session() as s:
        assert s.get(M.Referral, "S-101") is not None


# ---- legal holds ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind,ref", [("referral", "S-900"), ("patient", "pt-S-900"), ("tenant", None)])
def test_every_hold_scope_blocks_and_release_unblocks(kind, ref):
    e, _ = seeded_with_booking_and_score()
    close_old(e, "S-900")
    policy = RetentionPolicy({"closed_referral": 30, "outbox_event": 1})
    r = hold(e, kind, ref)
    assert r.status_code == 201, r.text
    held = purge(e, policy, dry_run=False, now=LATER)
    with e.session() as s:
        assert s.get(M.Referral, "S-900") is not None
    if kind == "tenant":
        assert {held.skipped[c] for c in policy.days} == {"tenant_legal_hold"} and held.counts == {}
    else:
        assert held.blocked["legal_hold"] == 1 and held.counts["closed_referral"] == 0
    rel = e.call("POST", f"/legal-holds/{r.json()['id']}/release", "priv", json={"release_ref": "REL-001", "rationale": "matter closed"})
    assert rel.status_code == 200 and rel.json()["active"] is False
    purge(e, policy, dry_run=False, now=LATER)
    with e.session() as s:
        assert s.get(M.Referral, "S-900") is None


def test_hold_endpoints_roles_validation_and_double_release(env):
    assert hold(env, "tenant", who="coord").status_code == 403
    assert env.call("GET", "/legal-holds", "coord").status_code == 403
    assert hold(env, "patient").status_code == 422 or hold(env, "patient").json()["error"]["code"] == "validation_error"
    assert hold(env, "tenant", "S-1").status_code == 422
    assert env.call("POST", "/legal-holds", "priv", json={"scope_kind": "tenant", "matter_ref": "x y", "rationale": "r"}).status_code == 422
    h = hold(env, "referral", "S-101").json()
    assert [x["id"] for x in env.call("GET", "/legal-holds", "priv").json()["items"]] == [h["id"]]
    assert env.call("POST", f"/legal-holds/{h['id']}/release", "coord", json={"release_ref": "REL-9", "rationale": "r"}).status_code == 403
    ok = env.call("POST", f"/legal-holds/{h['id']}/release", "priv", json={"release_ref": "REL-9", "rationale": "r"})
    assert ok.status_code == 200
    again = env.call("POST", f"/legal-holds/{h['id']}/release", "priv", json={"release_ref": "REL-9", "rationale": "r"})
    assert again.status_code == 409
    assert env.call("GET", "/legal-holds", "priv").json()["items"] == []
    assert len(env.call("GET", "/legal-holds?active_only=false", "priv").json()["items"]) == 1  # never deleted
    other = env.call("POST", f"/legal-holds/{h['id']}/release", "other_tenant", json={"release_ref": "REL-9", "rationale": "r"})
    assert other.status_code in (403, 404)


def test_other_tenants_holds_do_not_apply(env):
    r = env.call("POST", "/legal-holds", "other_tenant", json={"scope_kind": "tenant", "matter_ref": "MATTER-9", "rationale": "r"})
    assert r.status_code in (201, 403)  # whatever the matrix says, it can never reach tenant t1
    close_old(env, "S-101")
    rep = purge(env, RetentionPolicy({"closed_referral": 30}), dry_run=True)
    assert rep.counts["closed_referral"] == 1


# ---- simple classes ---------------------------------------------------------------------------------------------
def test_idempotency_receipts_and_finished_outbox_events_are_purged_by_age(env):
    slot = env.first_slot("S-101", "C-1")
    assert env.book("S-101", slot).status_code == 202
    with env.session() as s:
        for o in s.execute(select(M.OutboxEvent)).scalars():
            o.status, o.created_at = "done", NOW - timedelta(days=100)
        s.commit()
    receipts, outbox = count(env, M.IdempotencyReceipt), count(env, M.OutboxEvent)
    assert receipts >= 1 and outbox >= 1
    rep = purge(env, RetentionPolicy({"idempotency_receipt": 30, "outbox_event": 30}), dry_run=False, now=LATER)
    assert rep.counts["outbox_event"] == outbox and rep.counts["idempotency_receipt"] == receipts
    assert count(env, M.IdempotencyReceipt) == 0 and count(env, M.OutboxEvent) == 0


def test_pending_outbox_events_are_never_purged(env):
    slot = env.first_slot("S-101", "C-1")
    assert env.book("S-101", slot).status_code == 202
    with env.session() as s:
        for o in s.execute(select(M.OutboxEvent)).scalars():
            o.status, o.created_at = "pending", NOW - timedelta(days=900)
        s.commit()
    before = count(env, M.OutboxEvent)
    purge(env, RetentionPolicy({"outbox_event": 1}), dry_run=False, now=LATER)
    assert count(env, M.OutboxEvent) == before


# ---- the job ----------------------------------------------------------------------------------------------------
def claim(command: str = "job.purge") -> PM.JobClaim:
    return PM.sign_claim(PM.JobClaim("job-purge-1", TENANT, command, NOW + timedelta(hours=1)), WORKER_KEY)


def test_job_is_a_dry_run_by_default_audited_and_carries_no_identifiers():
    e, _ = seeded_with_booking_and_score()
    close_old(e, "S-900")
    out = run_retention(jc(e), claim(), RetentionPolicy({"closed_referral": 30}))
    assert out["dry_run"] and out["counts"]["closed_referral"] == 1
    with e.session() as s:
        assert s.get(M.Referral, "S-900") is not None
        row = s.execute(select(M.AuditEventRow).where(M.AuditEventRow.kind == "purge")).scalars().one()
        assert row.result == "dry_run" and "S-900" not in json.dumps(row.details) and "pt-S-900" not in json.dumps(row.details)


def test_executing_needs_an_approval_reference_and_the_right_command():
    e, _ = seeded_with_booking_and_score()
    close_old(e, "S-900")
    policy = RetentionPolicy({"closed_referral": 30})
    with pytest.raises(DomainError, match="approval reference"):
        run_retention(jc(e), claim(), policy, dry_run=False)
    with pytest.raises(DomainError, match="approval reference"):
        run_retention(jc(e), claim(), policy, dry_run=False, approval_ref="  ")
    with pytest.raises(DomainError):
        run_retention(jc(e), claim("job.reconcile"), policy, dry_run=False, approval_ref="CHG-1234")  # wrong command
    with e.session() as s:
        assert s.get(M.Referral, "S-900") is not None
    out = run_retention(jc(e), claim(), policy, dry_run=False, approval_ref="CHG-1234")
    assert out["counts"]["closed_referral"] == 1
    with e.session() as s:
        assert s.get(M.Referral, "S-900") is None
        rows = s.execute(select(M.AuditEventRow).where(M.AuditEventRow.kind == "purge")).scalars().all()
        assert rows[-1].result == "executed" and rows[-1].details["approval_ref"] == "CHG-1234"
        assert e.app.state.audit_sink.verify(s) is None  # the chain is still intact after a purge
