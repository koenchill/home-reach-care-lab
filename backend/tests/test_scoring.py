"""Scoring service, score lifecycle, monitoring and randomized-experiment tests (synthetic data only)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import homereach_features as FL
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool

from homereach.api.app import create_app
from homereach.api.auth import encode_claim
from homereach.api.settings import Settings
from homereach.persistence import models as M
from homereach.persistence import scores as SC
from homereach.policy import matrix as PM
from homereach.scoring import experiment as EX
from homereach.scoring import monitoring as MON
from homereach.scoring.artifact import (
    REGISTRY_FILE,
    LoadedModel,
    ModelLoadError,
    load_model,
)

from .apihelp import JOB_KEY, NOW, TENANT, Env
from .keyfiles import EPOCH_SEEN_FILE, make_key_dir

REG = str(Path(__file__).resolve().parents[2] / "app" / "science" / "artifacts" / "registry")
PRED = "/internal/v1/predictions"


def make_env(display: str = "display", flag: bool = True, **kw) -> Env:
    return Env(enable_pilot_prediction=flag, registry_dir=REG, score_display_mode=display, **kw)


def claim(command: str = "prediction.internal", tenant: str = TENANT, exp=None, key: bytes = JOB_KEY) -> dict:
    c = PM.sign_claim(PM.JobClaim("job-score-1", tenant, command, exp or NOW + timedelta(hours=1)), key)
    return {"x-job-claim": encode_claim(c)}


def body(appt_id: str, **over) -> dict:
    return {"appointment_id": appt_id, "cutoff": NOW.isoformat(), "prior_missed": 1, "contacts_before": 2,
            "travel_minutes": 20, "reminder_optin": 1, **over}


def predict(env: Env, appt_id: str, headers: dict | None = None, **over):
    return env.client.post(PRED, json=body(appt_id, **over), headers=headers if headers is not None else claim())


def booked(env: Env, ref: str = "S-101") -> dict:
    env.init()
    r = env.book(ref, env.first_slot(ref, "C-1"))
    assert r.status_code == 202, r.text
    return r.json()["appointment"]


@pytest.fixture
def env() -> Env:
    return make_env()


# ---- artifact loading --------------------------------------------------------------------------------------------
def test_committed_artifact_loads_and_is_demo_only():
    m = load_model(REG, NOW, "dev")
    assert m.demo_only and m.approval_status == "synthetic_demo_only"
    assert m.features == ("lead_days", "prior_missed", "contacts_before", "travel_minutes", "reminder_optin")
    assert 0 < m.threshold < 1


def _tampered(tmp_path: Path, mutate) -> Path:
    a = json.loads((Path(REG) / REGISTRY_FILE).read_text(encoding="utf-8"))
    mutate(a)
    (tmp_path / REGISTRY_FILE).write_text(json.dumps(a), encoding="utf-8")
    return tmp_path


def test_tampering_wrong_key_and_policy_failures_are_refused(tmp_path):
    with pytest.raises(ModelLoadError, match="digest"):
        load_model(_tampered(tmp_path, lambda a: a["coefficients"].__setitem__(0, 9.9)), NOW, "dev")
    with pytest.raises(ModelLoadError, match="digest"):
        load_model(_tampered(tmp_path, lambda a: a["approval"].__setitem__("status", "approved")), NOW, "dev")
    with pytest.raises(ModelLoadError, match="signature"):
        load_model(REG, NOW, "dev", key=b"some-other-key")
    with pytest.raises(ModelLoadError, match="production"):
        load_model(REG, NOW, "production")
    with pytest.raises(ModelLoadError, match="cannot read"):
        load_model(tmp_path / "missing", NOW, "dev")


def _released(tmp_path: Path, keys: Path, **approval) -> str:
    """A copy of the committed artifact, optionally with an approval record, signed by the release pipeline's private key."""
    from homereach.scoring import release
    from homereach.security import keyring as kr

    from .keyfiles import issuer_dir

    artifact = json.loads((Path(REG) / REGISTRY_FILE).read_text(encoding="utf-8"))
    artifact["approval"] = {**artifact["approval"], **approval}
    signed = release.sign_artifact(artifact, kr.load_ring_dir(issuer_dir(keys), "artifact"), recompute_digest=True)
    out = tmp_path / "registry"
    out.mkdir()
    (out / REGISTRY_FILE).write_text(json.dumps(signed), encoding="utf-8")
    return str(out)


def _production_settings(keys: Path, registry: str) -> Settings:
    return Settings(env="production", database_url="postgresql+psycopg://unused/unused", allowed_origins=(),
                    key_source="files", keys_dir=str(keys), enable_pilot_prediction=True, registry_dir=registry,
                    identity="oidc", oidc_issuer="https://idp.example.org", oidc_audience="homereach-api",
                    oidc_jwks_url="https://idp.example.org/jwks.json", oidc_role_map='{"coordinators": "coordinator"}',
                    epoch_seen_file=EPOCH_SEEN_FILE)


def test_production_app_refuses_to_start_with_demo_model(tmp_path):
    keys = make_key_dir(tmp_path / "keys", purposes=("audit", "lease", "job", "artifact"), production=True)
    registry = _released(tmp_path, keys)  # properly signed, so it is the approval policy that must refuse
    engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with pytest.raises(ModelLoadError, match="independent approval"):
        create_app(_production_settings(keys, registry), engine=engine, check_schema=False)  # the schema check has its own tests


def test_production_app_serves_a_released_approved_model_and_only_that(tmp_path):
    keys = make_key_dir(tmp_path / "keys", purposes=("audit", "lease", "job", "artifact"), production=True)
    registry = _released(tmp_path, keys, status="approved", approved_by="reviewer-1", approved_at="2026-10-01T00:00:00+00:00")
    engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    app = create_app(_production_settings(keys, registry), engine=engine, check_schema=False)
    assert app.state.model is not None and not app.state.model.demo_only
    assert not app.state.keys["artifact"].can_sign

    # the development-signed artifact, which anyone with the repository could have made, is refused by the same deployment
    with pytest.raises(ModelLoadError, match="signature"):
        create_app(_production_settings(keys, REG), engine=engine, check_schema=False)

def test_model_expires_and_validates_inputs():
    m = load_model(REG, NOW, "dev")
    m.ensure_current(NOW + timedelta(days=89))
    with pytest.raises(Exception, match="expired"):
        m.ensure_current(NOW + timedelta(days=91))
    ok = {"lead_days": 3, "prior_missed": 1, "contacts_before": 2, "travel_minutes": 20, "reminder_optin": 1}
    assert 0 < m.score(ok) < 1
    for bad in ({**ok, "outcome_cause": 1}, {**ok, "lead_days": 99}, {**ok, "travel_minutes": 20.5},
                {**ok, "reminder_optin": True}, {k: v for k, v in ok.items() if k != "lead_days"}):
        with pytest.raises(Exception, match="contract|range|integer"):
            m.score(bad)


# ---- prediction endpoint ------------------------------------------------------------------------------------------
def test_prediction_stores_one_immutable_bound_score(env):
    a = booked(env)
    r = predict(env, a["id"])
    assert r.status_code == 201, r.text
    j = r.json()
    assert 0 < j["probability"] < 1 and j["demo_only"] is True and j["displayed"] is False
    with env.session() as s:
        row = s.get(M.ScoreInstance, j["score_id"])
        assert row.appointment_id == a["id"] and row.referral_id == "S-101" and row.status == "active"
        assert row.planned_start == s.get(M.Appointment, a["id"]).start and row.cutoff == NOW
        assert row.feature_version == "booking-features-v1" and row.model_version.startswith("booking-logreg-")
        tz = s.get(M.Appointment, a["id"]).tz
        assert row.features["lead_days"] == FL.lead_days(FL.local_date(row.planned_start, tz), FL.local_date(NOW, tz))  # derived server-side
        assert row.features["travel_minutes"] == s.get(M.Appointment, a["id"]).travel_minutes == 20  # recorded at booking
        assert set(row.features) == {"lead_days", "prior_missed", "contacts_before", "travel_minutes", "reminder_optin"}
        before = (row.probability, dict(row.features), row.model_digest)
    second = predict(env, a["id"], prior_missed=4).json()
    with env.session() as s:
        old = s.get(M.ScoreInstance, j["score_id"])
        assert (old.probability, dict(old.features), old.model_digest) == before  # inputs never rewritten
        assert old.status == "invalidated" and old.invalidated_reason == "superseded"
        assert s.get(M.ScoreInstance, second["score_id"]).status == "active"


def test_prediction_is_machine_only_and_claim_bound(env):
    a = booked(env)
    humans = [{}, {"authorization": f"Bearer {env.token('coord')}"}, {"authorization": f"Bearer {env.token('admin')}"}]
    for h in humans:
        r = predict(env, a["id"], headers=h)
        assert r.status_code == 401, r.text  # humans cannot call the machine endpoint
    assert predict(env, a["id"], headers=claim(command="job.reconcile")).status_code == 403  # wrong command
    assert predict(env, a["id"], headers=claim(exp=NOW - timedelta(minutes=1))).status_code == 401  # expired
    assert predict(env, a["id"], headers=claim(key=b"not-the-job-key")).status_code == 403  # forged signature
    assert predict(env, a["id"], headers={"x-job-claim": "garbage"}).status_code == 401
    other = predict(env, a["id"], headers=claim(tenant="t2"))  # valid claim for another tenant cannot reach our appointment
    assert other.status_code == 404
    with env.session() as s:
        assert s.execute(select(M.ScoreInstance)).first() is None  # none of the denials had a side effect


def test_prediction_rejects_leaky_or_invalid_inputs(env):
    a = booked(env)
    assert predict(env, a["id"], outcome_cause=1).status_code == 422  # post-outcome column cannot be passed as a feature
    assert predict(env, a["id"], lead_days=3).status_code == 422  # lead time is derived, not supplied
    assert predict(env, a["id"], travel_minutes=20).status_code == 201  # the stored minutes, so the request agrees
    assert predict(env, a["id"], travel_minutes=500).status_code == 422  # a supplied integer that disagrees is refused
    assert predict(env, a["id"], prior_missed=1.5).status_code == 422
    assert predict(env, a["id"], reminder_optin=True).status_code == 422
    assert predict(env, a["id"], cutoff=(NOW + timedelta(days=1)).isoformat()).status_code == 422
    assert predict(env, a["id"], name="x").status_code == 422
    assert predict(env, "A-nope").status_code == 404


def test_prediction_disabled_without_pilot_flag():
    env = make_env(flag=False)
    a = booked(env)
    r = predict(env, a["id"])
    assert r.status_code == 404 and r.json()["error"]["code"] == "score_unavailable"
    assert env.call("GET", "/referrals/S-101/support-score").status_code == 404


def test_cancelled_appointment_cannot_be_scored(env):
    a = booked(env)
    c = env.call("POST", f"/appointments/{a['id']}/cancel", json={"category": "patient", "rationale": "patient asked",
                                                                  "expected_version": a["version"]},
                 headers={"idempotency-key": "cancel-score-001"})
    assert c.status_code == 200, c.text
    assert predict(env, a["id"]).status_code == 409


# ---- display rules --------------------------------------------------------------------------------------------------
def test_shadow_mode_never_displays(env):
    env = make_env(display="shadow")
    a = booked(env)
    assert predict(env, a["id"]).status_code == 201
    r = env.call("GET", "/referrals/S-101/support-score", "coord")
    assert r.status_code == 404 and r.json()["error"]["code"] == "score_unavailable"


def test_display_roles_assignment_logging_and_caveats(env):
    a = booked(env)
    predict(env, a["id"])
    for who in ("sched", "clin1", "ops", "sci", "recon", "audit"):
        assert env.call("GET", "/referrals/S-101/support-score", who).status_code == 403, who
    r = env.call("GET", "/referrals/S-101/support-score", "coord")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["demo_only"] is True and j["caveats"] and j["prohibited_uses"] and j["inputs"]["reminder_optin"] in (0, 1)
    assert env.call("GET", "/referrals/S-101/support-score", "rev").status_code == 200
    with env.session() as s:
        logs = s.execute(select(M.ScoreDisplayLog)).scalars().all()
        assert sorted(x.viewer for x in logs) == ["coord-1", "rev-1"] and all(x.score_id == j["score_id"] for x in logs)
        assert all(x.model_version == j["model_version"] for x in logs)
        assert env.app.state.audit_sink.verify(s) is None
        from homereach.persistence.models import AuditEventRow
        assert sum(1 for e in s.execute(select(AuditEventRow)).scalars() if e.kind == "score_display") == 2


def test_no_list_or_queue_endpoint_carries_a_score(env):
    a = booked(env)
    predict(env, a["id"])
    env.call("GET", "/referrals/S-101/support-score", "coord")
    for path in ("/referrals", "/workspace", "/referrals/S-101", f"/appointments/{a['id']}", "/export/downtime-schedule"):
        text = env.call("GET", path, "coord" if "export" not in path else "ops").text.lower()
        assert "probability" not in text and "support_score" not in text and "above_operating" not in text, path


def test_scores_are_invalidated_when_the_booking_changes(env):
    a = booked(env)
    sid = predict(env, a["id"]).json()["score_id"]

    def view():
        return env.call("GET", "/referrals/S-101/support-score", "coord")

    assert view().status_code == 200
    # lazy checks (a missed eager hook can never leak a stale score)
    with env.session() as s:
        s.get(M.Referral, "S-101").source_version = 2
        s.commit()
    r = view()
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "source_correction"
    with env.session() as s:
        s.get(M.Referral, "S-101").source_version = 1
        appt = s.get(M.Appointment, a["id"])
        appt.start = appt.start + timedelta(hours=1)
        s.commit()
    assert view().json()["error"]["details"]["reason"] == "rescheduled"
    with env.session() as s:
        appt = s.get(M.Appointment, a["id"])
        appt.start = appt.start - timedelta(hours=1)
        s.commit()
    assert view().status_code == 200
    model = env.app.state.model
    env.app.state.model = replace(model, digest="0" * 64)
    assert view().json()["error"]["details"]["reason"] == "model_replaced"
    env.app.state.model = model
    env.now = NOW + timedelta(days=2)
    assert view().json()["error"]["details"]["reason"] == "expired"
    env.now = NOW
    # eager hooks persist the invalidation
    with env.session() as s:
        assert SC.invalidate_for_referral(s, "S-101", "source_correction", NOW) == 1
        s.commit()
        assert s.get(M.ScoreInstance, sid).invalidated_reason == "source_correction"


def test_cancel_invalidates_the_score_eagerly(env):
    a = booked(env)
    sid = predict(env, a["id"]).json()["score_id"]
    c = env.call("POST", f"/appointments/{a['id']}/cancel", json={"category": "patient", "rationale": "patient asked",
                                                                  "expected_version": a["version"]},
                 headers={"idempotency-key": "cancel-score-002"})
    assert c.status_code == 200, c.text
    with env.session() as s:
        row = s.get(M.ScoreInstance, sid)
        assert row.status == "invalidated" and row.invalidated_reason == "appointment_cancelled"
    r = env.call("GET", "/referrals/S-101/support-score", "coord")
    assert r.status_code == 409 and r.json()["error"]["code"] == "score_expired"


# ---- experiments ----------------------------------------------------------------------------------------------------
ARMS = [{"key": "holdout", "label": "Usual care"},
        {"key": "support", "label": "Extra support", "interventions": ["reminder_call", "transport_help"], "score_visible": True}]


def exp_body(**over) -> dict:
    return {"title": "Reminder support pilot", "arms": ARMS, "holdout_fraction": 0.5,
            "primary_metric": "completed within 14 days of booking", "baseline_rate": 0.2, "min_detectable_effect": 0.05, **over}


def new_exp(env: Env, who: str = "sci", **over) -> dict:
    r = env.call("POST", "/experiments", who, json=exp_body(**over))
    assert r.status_code == 201, r.text
    return r.json()


def test_power_calculation_matches_hand_value_and_is_role_gated(env):
    r = env.call("POST", "/experiments/power-calculation", "sci",
                 json={"baseline_rate": 0.2, "min_detectable_effect": 0.05})
    assert r.status_code == 200 and 1090 <= r.json()["required_per_arm"] <= 1100
    assert EX.required_per_arm(0.2, 0.10) < EX.required_per_arm(0.2, 0.05)  # larger effects need fewer people
    assert env.call("POST", "/experiments/power-calculation", "coord",
                    json={"baseline_rate": 0.2, "min_detectable_effect": 0.05}).status_code == 403
    for bad in ({"baseline_rate": 1.2, "min_detectable_effect": 0.05}, {"baseline_rate": 0.2, "min_detectable_effect": 0},
                {"baseline_rate": 0.97, "min_detectable_effect": 0.05}):
        assert env.call("POST", "/experiments/power-calculation", "sci", json=bad).status_code == 422


def test_experiment_design_rules(env):
    env.init()
    assert env.call("POST", "/experiments", "coord", json=exp_body()).status_code == 403
    no_holdout = [ARMS[1], {"key": "b", "interventions": ["reminder_call"]}]
    leaky = [{"key": "holdout", "interventions": ["reminder_call"]}, ARMS[1]]
    shown = [{"key": "holdout", "score_visible": True}, ARMS[1]]
    unknown = [ARMS[0], {"key": "x", "interventions": ["shock_therapy"]}]
    empty = [ARMS[0], {"key": "x"}]
    for arms in (no_holdout, leaky, shown, unknown, empty):
        assert env.call("POST", "/experiments", "sci", json=exp_body(arms=arms)).status_code == 422
    for frac in (0.0, 0.01, 0.9):
        assert env.call("POST", "/experiments", "sci", json=exp_body(holdout_fraction=frac)).status_code == 422
    e = new_exp(env)
    assert e["status"] == "draft" and e["required_per_arm"] > 1000 and e["approval_ref"] is None
    assert env.call("POST", f"/experiments/{e['id']}/start", "sci", json={"approval_ref": "x"}).status_code == 422
    started = env.call("POST", f"/experiments/{e['id']}/start", "sci", json={"approval_ref": "GOV-2026-014"}).json()
    assert started["status"] == "running" and started["approval_ref"] == "GOV-2026-014"
    assert started["ethics_determined"] is False
    assert env.call("POST", f"/experiments/{e['id']}/start", "sci", json={"approval_ref": "GOV-2026-014"}).status_code == 409
    stopped = env.call("POST", f"/experiments/{e['id']}/stop", "ops", json={"rationale": "pilot complete"}).json()
    assert stopped["status"] == "stopped"
    assert env.call("POST", f"/experiments/{e['id']}/assignments", "coord", json={"referral_id": "S-101"}).status_code == 409


def _salt_for(unit: str, want_holdout: bool, arms=ARMS, frac=0.5) -> str:
    for i in range(500):
        salt = f"salt-{i}"
        if (EX.assign_arm(salt, unit, [dict(a, interventions=a.get("interventions", [])) for a in arms], frac)[0] == "holdout") == want_holdout:
            return salt
    raise AssertionError("no salt found")


def _running_exp(env: Env, unit: str, want_holdout: bool) -> dict:
    env.init()
    e = new_exp(env)
    env.call("POST", f"/experiments/{e['id']}/start", "sci", json={"approval_ref": "GOV-2026-014"})
    with env.session() as s:
        s.get(M.ExperimentDef, e["id"]).salt = _salt_for(unit, want_holdout)
        s.commit()
    return e


def test_assignment_is_deterministic_idempotent_and_never_chosen_by_the_caller(env):
    e = _running_exp(env, "S-101", want_holdout=False)
    a1 = env.call("POST", f"/experiments/{e['id']}/assignments", "coord", json={"referral_id": "S-101"})
    a2 = env.call("POST", f"/experiments/{e['id']}/assignments", "sched", json={"referral_id": "S-101"})
    assert a1.status_code == 201 and a1.json()["arm"] == "support" and a1.json()["created"] is True
    assert a2.json()["arm"] == "support" and a2.json()["created"] is False  # same arm no matter who asks
    assert env.call("POST", f"/experiments/{e['id']}/assignments", "coord",
                    json={"referral_id": "S-101", "arm": "holdout"}).status_code == 422  # no arm override field
    assert env.call("POST", f"/experiments/{e['id']}/assignments", "sci", json={"referral_id": "S-101"}).status_code == 403
    with env.session() as s:
        assert len(s.execute(select(M.ExperimentAssignment)).scalars().all()) == 1


def test_holdout_gets_usual_care_and_no_score(env):
    a = booked(env)
    predict(env, a["id"])
    assert env.call("GET", "/referrals/S-101/support-score", "coord").status_code == 200
    e = new_exp(env)
    env.call("POST", f"/experiments/{e['id']}/start", "sci", json={"approval_ref": "GOV-2026-014"})
    with env.session() as s:
        s.get(M.ExperimentDef, e["id"]).salt = _salt_for("S-101", True)
        s.commit()
    asg = env.call("POST", f"/experiments/{e['id']}/assignments", "coord", json={"referral_id": "S-101"}).json()
    assert asg["arm"] == "holdout" and asg["usual_care_only"] is True and asg["allowed_interventions"] == []
    hidden = env.call("GET", "/referrals/S-101/support-score", "coord")
    assert hidden.status_code == 404
    shadow_env = make_env(display="shadow")  # holdout and shadow mode are indistinguishable to the caller
    a2 = booked(shadow_env)
    predict(shadow_env, a2["id"])
    assert shadow_env.call("GET", "/referrals/S-101/support-score", "coord").json()["error"]["message"] == \
        hidden.json()["error"]["message"]
    r = env.call("POST", f"/experiments/{e['id']}/interventions", "coord", json={
        "referral_id": "S-101", "intervention": "reminder_call", "delivered_at": NOW.isoformat()})
    assert r.status_code == 409  # no study intervention for usual-care units
    with env.session() as s:
        assert s.execute(select(M.InterventionLog)).first() is None


def test_intervention_logging_rules_and_derived_score_informed(env):
    a = booked(env)
    predict(env, a["id"])
    e = new_exp(env)
    env.call("POST", f"/experiments/{e['id']}/start", "sci", json={"approval_ref": "GOV-2026-014"})
    with env.session() as s:
        s.get(M.ExperimentDef, e["id"]).salt = _salt_for("S-101", False)
        s.commit()
    path = f"/experiments/{e['id']}/interventions"
    ivn = {"referral_id": "S-101", "intervention": "reminder_call", "delivered_at": NOW.isoformat()}
    assert env.call("POST", path, "coord", json=ivn).status_code == 422  # not assigned yet
    env.call("POST", f"/experiments/{e['id']}/assignments", "coord", json={"referral_id": "S-101"})
    assert env.call("POST", path, "coord", json={**ivn, "intervention": "extra_outreach_attempt"}).status_code == 422
    assert env.call("POST", path, "coord", json={**ivn, "delivered_at": (NOW + timedelta(hours=2)).isoformat()}).status_code == 422
    assert env.call("POST", path, "clin1", json=ivn).status_code == 403
    first = env.call("POST", path, "coord", json=ivn)
    assert first.status_code == 201 and first.json()["score_informed"] is False  # coordinator had not viewed the score
    env.call("GET", "/referrals/S-101/support-score", "coord")
    second = env.call("POST", path, "coord", json={**ivn, "intervention": "transport_help"})
    assert second.json()["score_informed"] is True  # derived from the display log, never self-reported
    rep = env.call("GET", f"/experiments/{e['id']}/report", "ops").json()
    assert rep["assigned_by_arm"] == {"support": 1} and rep["interventions_by_arm"] == {"support": {"reminder_call": 1, "transport_help": 1}}
    assert rep["progress"]["complete"] is False and rep["sample_ratio_check"]["status"] == "insufficient_data"
    assert env.call("GET", f"/experiments/{e['id']}/report", "coord").status_code == 403


def test_assignment_split_matches_design_and_srm_check_flags_breakage():
    arms = [dict(a, interventions=a.get("interventions", [])) for a in ARMS]
    counts = {"holdout": 0, "support": 0}
    for i in range(6000):
        counts[EX.assign_arm("pilot-salt", f"R-{i}", arms, 0.2)[0]] += 1
    assert abs(counts["holdout"] / 6000 - 0.2) < 0.02
    assert EX.sample_ratio_check(counts, arms, 0.2)["status"] == "ok"
    skewed = {"holdout": 3000, "support": 3000}
    assert EX.sample_ratio_check(skewed, arms, 0.2)["status"] == "mismatch"
    assert EX.sample_ratio_check({"holdout": 5, "support": 5}, arms, 0.2)["status"] == "insufficient_data"
    for x, df, want in ((3.841, 1, 0.05), (5.991, 2, 0.05), (9.488, 4, 0.05), (0.0, 3, 1.0)):
        assert abs(EX._chi2_sf(x, df) - want) < 0.001


# ---- monitoring -----------------------------------------------------------------------------------------------------
def test_psi_and_shadow_comparison_primitives():
    base = [float(i % 10) for i in range(1000)]
    assert MON.psi(base, base) < 1e-9
    assert MON.psi(base, [x + 5 for x in base]) > MON.PSI_ACTION
    assert MON.level(0.05) == "stable" and MON.level(0.15) == "watch" and MON.level(0.3) == "action"
    rows = [{"features": {"a": 1}, "probability": 0.1}] * 10
    rep = MON.drift_report(rows, rows, ["a"])
    assert rep["status"] == "insufficient_data" and rep["overall"] == "unknown"  # never a reassuring "ok"
    xs = [i / 100 for i in range(100)]
    assert MON.shadow_comparison(xs, xs)["rank_correlation"] == 1.0
    assert MON.shadow_comparison(xs, xs[::-1])["rank_correlation"] == -1.0
    with pytest.raises(ValueError):
        MON.shadow_comparison([0.1], [0.1, 0.2])


def _seed_scores(env: Env, appt_id: str, n: int, days_ago: int, travel) -> None:
    with env.session() as s:
        for i in range(n):
            s.add(M.ScoreInstance(
                id=f"scr-seed-{days_ago}-{i}", tenant_id=TENANT, referral_id="S-101", referral_version=1, source_version=1,
                appointment_id=appt_id, planned_start=NOW + timedelta(days=3), cutoff=NOW - timedelta(days=days_ago),
                feature_version="booking-features-v1", model_version="m", model_digest="d", intended_use="x",
                features={"lead_days": i % 10, "prior_missed": i % 3, "contacts_before": i % 4, "travel_minutes": travel(i),
                          "reminder_optin": i % 2}, probability=0.1 + (i % 10) / 50, above_operating_point=False,
                computed_at=NOW - timedelta(days=days_ago, minutes=i), expires_at=NOW + timedelta(days=1),
                status="invalidated", requested_by="job:x"))
        s.commit()


def test_monitoring_endpoint_reports_drift_and_is_role_gated(env):
    a = booked(env)
    assert env.call("GET", "/monitoring/model", "coord").status_code == 403
    empty = env.call("GET", "/monitoring/model", "sci").json()
    assert empty["drift"]["status"] == "insufficient_data" and empty["demo_only"] is True
    _seed_scores(env, a["id"], 300, 14, lambda i: 10 + i % 30)
    _seed_scores(env, a["id"], 300, 2, lambda i: 10 + i % 30)
    stable = env.call("GET", "/monitoring/model", "sci").json()["drift"]
    assert stable["status"] == "assessed" and stable["overall"] == "stable"
    _seed_scores(env, a["id"], 300, 1, lambda i: 70 + i % 20)  # recent window now includes a shifted population
    drifted = env.call("GET", "/monitoring/model", "ops").json()["drift"]
    assert drifted["features"]["travel_minutes"]["level"] in ("watch", "action") and drifted["overall"] != "stable"


# ---- contract -------------------------------------------------------------------------------------------------------
def test_openapi_marks_pilot_only_routes(env):
    paths = env.app.openapi()["paths"]
    assert paths[PRED]["post"]["x-pilot-only"] is True
    assert paths["/api/v1/referrals/{referral_id}/support-score"]["get"]["x-pilot-only"] is True
    assert paths["/api/v1/monitoring/model"]["get"]["x-pilot-only"] is True
    assert isinstance(load_model(REG, NOW, "dev"), LoadedModel)


def test_lead_time_is_counted_in_calendar_days_in_the_visits_time_zone_as_training_counts_it(env):
    """A cutoff the evening before a morning visit is 1 day of lead time in training; elapsed-time counting would say 0."""
    from zoneinfo import ZoneInfo

    a = booked(env)
    with env.session() as s:
        appt = s.get(M.Appointment, a["id"])
        zone = ZoneInfo(appt.tz)
        start_local = appt.start.astimezone(zone)
    evening = (start_local - timedelta(days=1)).replace(hour=23, minute=30, second=0, microsecond=0)
    assert (appt.start - evening).days == 0 and start_local.date() != evening.date()  # the case that used to be miscounted
    env.now = evening + timedelta(minutes=10)
    r = predict(env, a["id"], headers=claim(exp=env.now + timedelta(hours=1)), cutoff=evening.isoformat())
    assert r.status_code == 201, r.text
    with env.session() as s:
        assert s.get(M.ScoreInstance, r.json()["score_id"]).features["lead_days"] == 1
