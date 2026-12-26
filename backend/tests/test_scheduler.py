"""One job tick, and a trace id on the request log (OPS-6, INT-4, OPS-5)."""

from __future__ import annotations

import json
import logging
from datetime import timedelta

import pytest

from homereach.integration.fakes import FakeNotifier, FakeScheduler
from homereach.integration.tick import COMMANDS, tick
from homereach.observability.context import parse_traceparent
from homereach.observability.logs import JsonFormatter
from homereach.scheduler.__main__ import main

from .apihelp import Env
from .test_integration import claim, jc

TRACE = "00-" + "ab" * 16 + "-" + "cd" * 8 + "-01"


@pytest.fixture()
def env():
    running = Env()
    running.init()
    return running


def test_a_tick_writes_the_booking_delivers_the_notice_and_does_not_purge(env: Env):
    env.book("S-101", env.first_slot("S-101", "C-1"), key="tick-book-0001")
    claims = {name: claim(name) for name in COMMANDS}
    report = tick(jc(env), claims, scheduler=FakeScheduler(), notifier=FakeNotifier())
    assert report["job.writeback_schedule"]["confirmed"] == 1
    assert report["job.send_notice"]["delivered"] == 1
    assert report["job.publish_analytical"]["copied"] >= 1
    assert report["job.purge"]["dry_run"] is True
    assert report["job.purge"]["status"] == "ok"
    again = tick(jc(env), claims, scheduler=FakeScheduler(), notifier=FakeNotifier())
    assert again["job.writeback_schedule"]["confirmed"] == 0
    assert again["job.send_notice"].get("delivered", 0) == 0
    assert again["job.publish_analytical"]["copied"] == 0
    assert again["job.purge"]["dry_run"] is True


def test_a_refused_claim_does_not_stop_the_other_commands(env: Env):
    expired = claim("job.publish_analytical", ttl=timedelta(seconds=-1))
    report = tick(jc(env), {"job.publish_analytical": expired, "job.purge": claim("job.purge")})
    assert report["job.publish_analytical"]["status"] == "refused"
    assert report["job.purge"]["status"] == "ok" and report["job.purge"]["dry_run"] is True
    mismatch = tick(jc(env), {"job.purge": claim("job.publish_analytical")})
    assert mismatch["job.purge"]["status"] == "refused"


def test_a_failing_command_does_not_stop_the_lone_worker_alerts(env: Env):
    class Broken(FakeScheduler):
        def writeback(self, idempotency_key, appointment):
            raise ConnectionError("patient pt-123 could not be sent")

    env.book("S-101", env.first_slot("S-101", "C-1"), key="tick-book-0002")
    report = tick(jc(env), {name: claim(name) for name in COMMANDS}, scheduler=Broken(), notifier=FakeNotifier())
    assert report["job.writeback_schedule"] == {"status": "failed", "reason": "ConnectionError"}  # the type only, never the message
    assert report["job.raise_safety"]["status"] == "ok"


def test_a_tick_does_not_invent_a_notice_port_or_a_scheduler(env: Env):
    report = tick(
        jc(env),
        {
            "job.send_notice": claim("job.send_notice"),
            "job.writeback_schedule": claim("job.writeback_schedule"),
            "job.reconcile": claim("job.reconcile"),
        },
    )
    assert report["job.send_notice"] == {"status": "skipped", "reason": "no notice port"}
    assert report["job.writeback_schedule"]["reason"] == "no scheduler port"
    assert report["job.reconcile"]["reconciled"] == "skipped"
    assert report["job.publish_analytical"]["reason"] == "no claim"


def test_scheduler_off_does_not_open_a_database(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("HOMEREACH_SCHEDULER", raising=False)
    monkeypatch.setenv("HOMEREACH_DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'nope.sqlite'}")
    assert main([]) == 0
    assert capsys.readouterr().out.strip() == "scheduler is off"
    assert not (tmp_path / "nope.sqlite").exists()


def test_scheduler_on_with_no_claims_runs_one_empty_tick(tmp_path, monkeypatch, capsys):
    claims = tmp_path / "claims"
    claims.mkdir()
    monkeypatch.setenv("HOMEREACH_SCHEDULER", "on")
    monkeypatch.setenv("HOMEREACH_SCHEDULER_CLAIMS", str(claims))
    monkeypatch.setenv("HOMEREACH_DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'sched.sqlite'}")
    monkeypatch.setenv("HOMEREACH_ENV", "dev")
    assert main([]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["job.purge"]["status"] == "skipped"
    assert body["job.publish_analytical"]["status"] == "skipped"


def test_a_bad_scheduler_mode_is_refused(monkeypatch, capsys):
    monkeypatch.setenv("HOMEREACH_SCHEDULER", "sometimes")
    assert main([]) == 2
    assert "HOMEREACH_SCHEDULER" in capsys.readouterr().err


def test_a_due_visit_raises_one_safety_alert_and_a_second_tick_does_not(env: Env):
    from datetime import timedelta

    from .test_safety_alerts import GRACE, checked_in

    visit = checked_in(env)
    later = visit["end"] + GRACE + timedelta(minutes=1)
    claims = {"job.raise_safety": claim("job.raise_safety", ttl=timedelta(days=3))}
    first = tick(jc(env, later), claims)
    assert first["job.raise_safety"] == {"status": "ok", "raised": 1}
    second = tick(jc(env, later + timedelta(minutes=5)), claims)
    assert second["job.raise_safety"]["raised"] == 0


def test_the_audit_pass_runs_only_when_the_tick_is_asked(env: Env):
    skipped = tick(jc(env), {})
    assert skipped["audit.full_pass"]["status"] == "skipped"
    ran = tick(jc(env), {}, audit_full_pass="job")
    assert ran["audit.full_pass"]["status"] == "ok"
    assert ran["audit.full_pass"]["bad"] == 0
    assert ran["audit.full_pass"]["seq"] >= 0


def test_a_traceparent_is_the_correlation_id_when_none_is_named(env: Env):
    from sqlalchemy import select

    from homereach.persistence import models as M

    trace = "ab" * 16
    header = "00-" + trace + "-" + ("cd" * 8) + "-01"
    slot = env.first_slot("S-101", "C-1")
    version = env.call("GET", "/referrals/S-101").json()["version"]
    booked = env.call(
        "POST",
        "/appointments",
        json={
            "referral_id": "S-101",
            "clinician_id": slot["clinician_id"],
            "start": slot["start"],
            "expected_referral_version": version,
            "rationale": "Patient selected a feasible slot.",
        },
        headers={"idempotency-key": "trace-book-0001", "traceparent": header},
    )
    assert booked.status_code == 202, booked.text
    with env.session() as s:
        rows = (
            s.execute(select(M.AuditEventRow).order_by(M.AuditEventRow.seq.desc()).limit(8)).scalars().all()
        )
    assert any(row.correlation_id == trace for row in rows)
    named = "corr-explicit-01"
    again = env.call("GET", "/referrals/S-101", headers={"x-correlation-id": named, "traceparent": header})
    assert again.status_code == 200
    with env.session() as s:
        latest = (
            s.execute(select(M.AuditEventRow).order_by(M.AuditEventRow.seq.desc()).limit(3)).scalars().all()
        )
    assert any(row.correlation_id == named for row in latest)


def test_traceparent_is_kept_on_the_json_log_and_a_bad_header_is_dropped():
    assert parse_traceparent(TRACE.upper()) == ("ab" * 16, "cd" * 8)
    assert parse_traceparent("00-" + "0" * 32 + "-" + "cd" * 8 + "-01") is None
    assert parse_traceparent("not-a-header") is None
    record = logging.LogRecord("homereach", logging.INFO, "", 0, "request", (), None)
    record.trace_id = "ab" * 16
    record.note = "Jane Doe"
    doc = json.loads(JsonFormatter().format(record))
    assert doc["trace_id"] == "ab" * 16
    assert doc["note"] == "[REDACTED]"
