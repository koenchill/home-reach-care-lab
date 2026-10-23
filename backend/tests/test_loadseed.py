"""Synthetic volume for load tests (OPS-10): what it writes, what it refuses, and that the API still works on top of it."""

from __future__ import annotations

import io
import json
from collections import Counter

import pytest
from sqlalchemy import func, select

from homereach import loadseed
from homereach.persistence import models as M

from .apihelp import NOW, TENANT, Env


def seeded(referrals: int = 120, clinicians: int = 6, **kw) -> Env:
    env = Env()
    with env.session() as s:
        report = loadseed.seed_volume(s, TENANT, referrals=referrals, clinicians=clinicians, now=NOW, **kw)
        s.commit()
    env.report = report  # type: ignore[attr-defined]
    return env


def count(env: Env, model, *where) -> int:
    with env.session() as s:
        return s.execute(select(func.count()).select_from(model).where(*where)).scalar_one()


def test_it_writes_the_counts_it_reports_and_marks_everything_synthetic():
    env = seeded(120, 6)
    assert env.report["referrals"] == 120 and env.report["clinicians"] == 6
    assert count(env, M.Referral) == 120 and count(env, M.Clinician) == 6
    assert count(env, M.Referral, M.Referral.source_system != "synthetic") == 0
    with env.session() as s:
        ids = s.execute(select(M.Referral.id, M.Referral.patient_ref)).all()
    assert all(i.startswith("L-") for i, _ in ids)
    assert all(p.startswith("pt-") and len(p) == 13 for _, p in ids)  # opaque hashed references, no identifiers
    assert count(env, M.Verification) == env.report["verifications"] > 0


def test_the_mix_has_every_state_and_most_are_open_work():
    env = seeded(400, 4)
    with env.session() as s:
        states = Counter(s.execute(select(M.Referral.state)).scalars())
    assert set(states) == {"ready", "validation_pending", "on_hold", "needs_clinical_review"}
    assert states["ready"] > states["on_hold"]


def test_the_same_seed_gives_the_same_rows_and_another_seed_does_not():
    def fingerprint(env: Env):
        with env.session() as s:
            return s.execute(select(M.Referral.id, M.Referral.state, M.Referral.region, M.Referral.service_priority).order_by(M.Referral.id)).all()

    assert fingerprint(seeded(80, 3, seed=7)) == fingerprint(seeded(80, 3, seed=7))
    assert fingerprint(seeded(80, 3, seed=7)) != fingerprint(seeded(80, 3, seed=8))


def test_it_refuses_a_tenant_that_holds_referrals_from_a_real_source():
    env = Env()
    env.init()
    with env.session() as s:
        s.get(M.Referral, "S-101").source_system = "fhir-partner"
        s.commit()
    with env.session() as s, pytest.raises(loadseed.SeedRefused, match="real source"):
        loadseed.seed_volume(s, TENANT, referrals=5, clinicians=1, now=NOW)
    assert count(env, M.Referral, M.Referral.id.like("L-%")) == 0


def test_it_refuses_to_run_twice_and_a_reset_makes_room_again():
    env = seeded(30, 2)
    with env.session() as s, pytest.raises(loadseed.SeedRefused, match="already exist"):
        loadseed.seed_volume(s, TENANT, referrals=5, clinicians=1, now=NOW)
    assert env.call("POST", "/workspace/reset", "admin", json={}).status_code == 200
    assert count(env, M.Referral) == 0 and count(env, M.Clinician) == 0
    with env.session() as s:
        loadseed.seed_volume(s, TENANT, referrals=5, clinicians=1, now=NOW)
        s.commit()
    assert count(env, M.Referral) == 5


@pytest.mark.parametrize(("referrals", "clinicians"), [(-1, 1), (loadseed.MAX_REFERRALS + 1, 1), (1, -1), (1, loadseed.MAX_CLINICIANS + 1)])
def test_sizes_outside_the_limits_are_refused(referrals, clinicians):
    env = Env()
    with env.session() as s, pytest.raises(loadseed.SeedRefused, match="must be"):
        loadseed.seed_volume(s, TENANT, referrals=referrals, clinicians=clinicians, now=NOW)


def test_it_adds_to_the_standard_seed_without_disturbing_it():
    env = Env()
    env.init()
    with env.session() as s:
        loadseed.seed_volume(s, TENANT, referrals=50, clinicians=3, now=NOW)
        s.commit()
    assert count(env, M.Referral) == 60 and count(env, M.Clinician) == 7
    assert env.call("GET", "/referrals/S-101").status_code == 200
    assert env.call("POST", "/workspace/initialize", json={}).json()["initialized"] is False  # still initialised, not seeded twice


def test_a_tenant_that_was_not_initialised_is_marked_so_initialize_does_not_layer_on_top():
    env = seeded(10, 1)
    with env.session() as s:
        assert s.get(M.Tenant, TENANT).initialized_at is not None
    assert env.call("POST", "/workspace/initialize", json={}).json()["initialized"] is False


def test_the_api_reads_work_at_this_size_and_the_ids_are_found_the_way_the_harness_finds_them():
    env = seeded(150, 8)
    w = env.call("GET", "/workspace")
    assert w.status_code == 200
    ids = [r["id"] for r in w.json()["queue"]]
    page = w.json()["page"]  # the workspace is paged: the first page is capped, the total is still reported
    assert len(ids) == page["limit"] == 50 and page["total_open"] == 150 and page["next_cursor"] is not None
    assert all(i.startswith("L-") for i in ids)
    ready = next(r["id"] for r in w.json()["queue"] if r["state"] == "ready")
    assert env.call("GET", f"/referrals/{ready}").status_code == 200
    assert env.call("GET", f"/referrals/{ready}/slots").status_code == 200


# ---- the command ------------------------------------------------------------------------------------------------------
def run(monkeypatch, tmp_path, *args, env=None):
    monkeypatch.setenv("HOMEREACH_DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'seed.db'}")
    monkeypatch.setenv("HOMEREACH_ENV", env or "dev")
    out, err = io.StringIO(), io.StringIO()
    code = loadseed.main(list(args), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_the_command_creates_the_schema_free_report_and_refuses_a_second_run(monkeypatch, tmp_path):
    from homereach.persistence.db import make_engine
    from homereach.persistence.models import Base

    monkeypatch.setenv("HOMEREACH_DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'seed.db'}")
    Base.metadata.create_all(make_engine(f"sqlite+pysqlite:///{tmp_path / 'seed.db'}"))
    code, out, _ = run(monkeypatch, tmp_path, "--tenant", "t1", "--referrals", "20", "--clinicians", "2")
    assert code == 0
    assert json.loads(out) == {"tenant": "t1", "seed": 1, "referrals": 20, "clinicians": 2, "verifications": json.loads(out)["verifications"]}
    code, _, err = run(monkeypatch, tmp_path, "--tenant", "t1", "--referrals", "5")
    assert code == 1 and "already exist" in err


def test_production_settings_need_the_staging_flag(monkeypatch, tmp_path):
    code, out, err = run(monkeypatch, tmp_path, "--tenant", "t1", "--referrals", "5", env="production")
    assert code == 2 and out == "" and "--staging" in err
