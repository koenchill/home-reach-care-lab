"""The retention purge command line (OPS-6). Synthetic data only; the periods here are test values, not policy."""

from __future__ import annotations

import dataclasses
import io
import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from homereach.api.auth import encode_claim
from homereach.persistence import models as M
from homereach.policy import matrix as PM
from homereach.retention import runner

from .apihelp import JOB_KEY, NOW, TENANT, Env

PERIODS = '{"outbox_event": 30}'


def claim_header(command: str = "job.purge", tenant: str = TENANT, ttl: timedelta = timedelta(hours=1)) -> str:
    return encode_claim(PM.sign_claim(PM.JobClaim("job-purge-1", tenant, command, NOW + ttl), JOB_KEY))


def outbox(env: Env) -> int:
    with env.session() as s:
        return s.execute(select(func.count()).select_from(M.OutboxEvent)).scalar_one()


@pytest.fixture
def env() -> Env:
    e = Env(retention_days=PERIODS)
    e.init()
    assert e.book("S-101", e.first_slot("S-101", "C-1")).status_code == 202
    with e.session() as s:
        for o in s.execute(select(M.OutboxEvent)).scalars():
            o.status, o.created_at = "done", NOW - timedelta(days=100)
        s.commit()
    assert outbox(e) >= 1
    return e


@pytest.fixture
def cli(env: Env, monkeypatch: pytest.MonkeyPatch):
    """Run `main` against the test database, with the settings the environment would supply."""
    import homereach.api.settings as settings_module
    import homereach.persistence.db as db_module

    monkeypatch.setattr(settings_module, "Settings", lambda: env.settings)
    monkeypatch.setattr(db_module, "make_engine", lambda url=None: env.app.state.engine)

    def call(*args: str, claim: str | None = None):
        out, err = io.StringIO(), io.StringIO()
        code = runner.main(["--tenant", TENANT, "--claim-file", "-", *args], stdin=io.StringIO(claim_header() if claim is None else claim),
                           out=out, err=err, clock=lambda: NOW)
        return code, out.getvalue(), err.getvalue()

    return call


def test_default_is_a_dry_run_that_counts_and_deletes_nothing(env: Env, cli):
    before = outbox(env)
    code, out, err = cli()
    assert code == 0, err
    assert err == ""
    report = json.loads(out)
    assert report["mode"] == "dry_run" and report["dry_run"] is True and report["tenant"] == TENANT
    assert report["counts"]["outbox_event"] == before and report["periods"] == {"outbox_event": 30}
    assert outbox(env) == before
    with env.session() as s:
        row = s.execute(select(M.AuditEventRow).where(M.AuditEventRow.kind == "purge")).scalars().one()
        assert row.result == "dry_run"


def test_executing_needs_an_approval_reference_and_deletes_nothing_without_one(env: Env, cli):
    before = outbox(env)
    code, out, err = cli("--execute")
    assert code == 2 and out == "" and "--approval-ref" in err
    code, out, err = cli("--execute", "--approval-ref", "   ")
    assert code == 2 and out == "" and outbox(env) == before


def test_execute_with_an_approval_reference_deletes_and_audits_it(env: Env, cli):
    code, out, err = cli("--execute", "--approval-ref", "CHG-1234")
    assert code == 0, err
    assert json.loads(out)["mode"] == "executed" and outbox(env) == 0
    with env.session() as s:
        rows = s.execute(select(M.AuditEventRow).where(M.AuditEventRow.kind == "purge")).scalars().all()
        assert rows[-1].result == "executed" and rows[-1].details["approval_ref"] == "CHG-1234"
        assert env.app.state.audit_sink.verify(s) is None


def test_executing_with_no_period_configured_is_refused_but_a_dry_run_is_allowed(env: Env, cli, monkeypatch: pytest.MonkeyPatch):
    import homereach.api.settings as settings_module

    unset = dataclasses.replace(env.settings, retention_days="")
    monkeypatch.setattr(settings_module, "Settings", lambda: unset)
    before = outbox(env)
    code, out, err = cli("--execute", "--approval-ref", "CHG-1234")
    assert code == 1 and "no retention period" in err and outbox(env) == before
    code, out, _ = cli()
    assert code == 0 and json.loads(out)["skipped"]["outbox_event"] == "no_period_configured"


@pytest.mark.parametrize(
    "claim",
    [claim_header("job.reconcile"), claim_header(ttl=-timedelta(minutes=1)), "not-a-claim", claim_header(tenant="t-other")],
    ids=["wrong command", "expired", "garbage", "other tenant"],
)
def test_a_bad_claim_is_refused_and_nothing_is_deleted(env: Env, cli, claim: str):
    before = outbox(env)
    code, out, err = cli("--execute", "--approval-ref", "CHG-1234", claim=claim)
    assert code == 1 and out == "" and err.startswith(("refused:", "error:"))
    assert outbox(env) == before


def test_a_claim_from_before_the_current_recovery_epoch_is_refused(env: Env, cli):
    assert env.call("POST", "/system/recovery-epoch/advance", "admin", json={"expected_epoch": 0, "rationale": "restore drill"}).status_code == 200
    before = outbox(env)
    code, out, err = cli("--execute", "--approval-ref", "CHG-1234")  # the helper claim carries epoch 0
    assert code == 1 and err.startswith("refused:") and outbox(env) == before


def test_a_legal_hold_on_the_tenant_wins_over_the_command(env: Env, cli):
    hold = env.call("POST", "/legal-holds", "priv", json={"scope_kind": "tenant", "matter_ref": "MATTER-001", "rationale": "preserve records"})
    assert hold.status_code in (200, 201), hold.text
    before = outbox(env)
    code, out, _ = cli("--execute", "--approval-ref", "CHG-1234")
    assert code == 0 and json.loads(out)["skipped"]["outbox_event"] == "tenant_legal_hold" and outbox(env) == before


def test_the_report_carries_counts_never_identifiers(env: Env, cli):
    code, out, _ = cli()
    assert code == 0 and "S-101" not in out and "C-1" not in out


def test_the_claim_can_come_from_a_file_and_a_missing_file_is_an_error(env: Env, cli, tmp_path):
    f = tmp_path / "claim.txt"
    f.write_text(claim_header() + "\n", encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()
    assert runner.main(["--tenant", TENANT, "--claim-file", str(f)], out=out, err=err, clock=lambda: NOW) == 0
    err2 = io.StringIO()
    assert runner.main(["--tenant", TENANT, "--claim-file", str(tmp_path / "nope.txt")], out=io.StringIO(), err=err2, clock=lambda: NOW) == 1
    assert err2.getvalue().startswith("error:")


def test_missing_arguments_are_misuse():
    assert runner.main(["--tenant", TENANT], out=io.StringIO(), err=io.StringIO()) == 2


def test_the_module_runs_as_a_command_and_reports_misuse():
    import subprocess
    import sys

    done = subprocess.run([sys.executable, "-m", "homereach.retention"], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 2 and "--tenant" in done.stderr
