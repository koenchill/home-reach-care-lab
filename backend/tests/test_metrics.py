"""OPS-5: metrics endpoint, SLI measurements, JSON logs, and the SLI to metric to alert to runbook chain."""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update

from homereach.observability import measure
from homereach.observability.logs import JsonFormatter, configure_logging
from homereach.observability.metrics import AppMetrics, Registry
from homereach.observability.slo import GAPS, SLIS, incomplete
from homereach.persistence import models as M

from .apihelp import NOW, Env
from .test_ops_config import prod
from .test_scoring import booked, make_env, predict

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "metrics-token-for-tests"
AUTH = {"authorization": f"Bearer {TOKEN}"}


def sample(text: str, name: str, **labels: str) -> float | None:
    """The value of one sample line, or None when the series is absent."""
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        head, _, value = line.rpartition(" ")
        m = re.fullmatch(r"([a-z_]+)(?:\{(.*)\})?", head)
        if not m or m.group(1) != name:
            continue
        found = dict(re.findall(r'(\w+)="([^"]*)"', m.group(2) or ""))
        if found == labels:
            return float(value)
    return None


def scrape(env: Env) -> str:
    r = env.client.get("/metrics", headers=AUTH)
    assert r.status_code == 200, r.text
    return r.text


@pytest.fixture
def env() -> Env:
    return Env(metrics_token=TOKEN)


# ---- exposition format -----------------------------------------------------------------------------------------------
def test_exposition_format_for_counter_gauge_and_histogram():
    r = Registry()
    c = r.counter("t_total", "A counter.", ("kind",))
    g = r.gauge("t_gauge", "A gauge.")
    h = r.histogram("t_seconds", "A histogram.", (), (0.1, 1.0))
    c.inc(kind='a"b\\c\nd')
    c.inc(2, kind="x")
    g.set(1.5)
    h.observe(0.05)
    h.observe(0.5)
    h.observe(5)
    text = r.render()
    assert "# TYPE t_total counter" in text and "# TYPE t_gauge gauge" in text and "# TYPE t_seconds histogram" in text
    assert 't_total{kind="a\\"b\\\\c\\nd"} 1' in text  # quote, backslash and newline are escaped
    assert 't_total{kind="x"} 2' in text
    assert "t_gauge 1.5" in text
    assert 't_seconds_bucket{le="0.1"} 1' in text and 't_seconds_bucket{le="1.0"} 2' in text and 't_seconds_bucket{le="+Inf"} 3' in text
    assert "t_seconds_count 3" in text and text.endswith("\n")


def test_labels_must_match_and_counters_only_go_up():
    r = Registry()
    c = r.counter("t_total", "x", ("a",))
    with pytest.raises(ValueError):
        c.inc(b="1")
    with pytest.raises(ValueError):
        c.inc(-1, a="1")
    with pytest.raises(ValueError):
        r.counter("t_total", "again")


# ---- the endpoint ------------------------------------------------------------------------------------------------------
def test_metrics_is_off_without_a_token():
    e = Env()
    assert e.client.get("/metrics").status_code == 404
    assert e.client.get("/metrics", headers=AUTH).status_code == 404


def test_metrics_requires_the_token(env):
    assert env.client.get("/metrics").status_code == 401
    r = env.client.get("/metrics", headers={"authorization": "Bearer wrong"})
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert env.client.get("/metrics", headers={"authorization": TOKEN}).status_code == 401  # needs the Bearer scheme
    r = env.client.get("/metrics", headers=AUTH)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain; version=0.0.4")


def test_metrics_is_not_in_the_openapi_contract(env):
    assert "/metrics" not in env.app.openapi()["paths"]


# ---- request metrics ---------------------------------------------------------------------------------------------------
def test_requests_are_labelled_by_route_template_and_carry_no_identifiers(env):
    env.init()
    assert env.call("GET", "/referrals/S-101").status_code == 200
    assert env.call("GET", "/referrals/S-102").status_code == 200
    assert env.call("GET", "/referrals/NOPE-1").status_code == 404
    text = scrape(env)
    route = "/api/v1/referrals/{referral_id}"
    assert sample(text, "homereach_http_requests_total", method="GET", route=route, status="200") == 2
    assert sample(text, "homereach_http_requests_total", method="GET", route=route, status="404") == 1
    assert sample(text, "homereach_http_request_duration_seconds_count", method="GET", route=route) == 3
    for forbidden in ("S-101", "S-102", "NOPE-1", "coord-1", "tenant=", "tenant_id", "user", "actor"):
        assert forbidden not in text


def test_unknown_paths_share_one_label_and_probes_are_not_counted(env):
    for i in range(3):
        assert env.client.get(f"/no/such/path/{i}").status_code == 404
    env.client.get("/healthz")
    env.client.get("/readyz")
    text = scrape(env)
    assert sample(text, "homereach_http_requests_total", method="GET", route="unmatched", status="404") == 3
    assert "/healthz" not in text and "/readyz" not in text and "/no/such" not in text


def test_guard_rejections_and_escaped_exceptions_are_counted(env):
    @env.app.get("/boom", include_in_schema=False)
    def boom():
        raise RuntimeError("secret-looking message")

    env.init()
    rejected = env.call("POST", "/workspace/initialize", content=b"x", headers={"content-type": "application/octet-stream"})
    assert 400 <= rejected.status_code < 500
    assert env.client.get("/boom").status_code == 500
    text = scrape(env)
    assert sample(text, "homereach_http_requests_total", method="GET", route="/boom", status="500") == 1
    # a guard rejection happens before routing, so it has no route template to report
    assert sample(text, "homereach_http_requests_total", method="POST", route="unmatched", status=str(rejected.status_code)) == 1
    assert "secret-looking" not in text


def test_request_log_line_has_request_id_route_status_and_no_url(env, caplog):
    env.init()
    with caplog.at_level(logging.INFO, logger="homereach"):
        r = env.call("GET", "/referrals/S-101?note=jane.doe@example.org")
    rec = next(x for x in caplog.records if x.getMessage() == "request")
    assert rec.request_id == r.headers["x-request-id"]
    assert (rec.method, rec.route, rec.status) == ("GET", "/api/v1/referrals/{referral_id}", 200)
    assert "jane.doe" not in json.dumps(rec.__dict__, default=str)


# ---- database-derived measurements -------------------------------------------------------------------------------------
def test_a_fresh_system_is_measured_where_it_can_be_and_a_gap_elsewhere(env):
    text = scrape(env)
    measured = {s.name: sample(text, "homereach_sli_measured", sli=s.name) for s in SLIS}
    assert set(measured) == {s.name for s in SLIS}
    assert measured["api_availability"] == measured["api_latency_p95"] == 1
    assert measured["queue_lag"] == measured["outbox_dead"] == measured["unreconciled_reservations"] == measured["identity_review_overdue"] == 1
    assert measured["inbound_quarantine_overdue"] == 1 and sample(text, "homereach_inbound_quarantined_overdue") == 0
    assert measured["referral_past_sla"] == 1 and sample(text, "homereach_referrals_past_sla") == 0
    assert measured["countersign_lapsed"] == 1
    assert sample(text, "homereach_identity_reviews_overdue") == 0
    assert sample(text, "homereach_countersignatures_lapsed") == 0
    assert sample(text, "homereach_outbox_events", status="dead") == 0
    assert sample(text, "homereach_queue_oldest_age_seconds") == 0 and sample(text, "homereach_unreconciled_reservations") == 0
    assert measured["audit_chain_integrity"] == 1 and sample(text, "homereach_audit_chain_failures") == 0  # an empty chain verifies
    assert measured["audit_chain_lock_timeout"] == 1 and sample(text, "homereach_audit_chain_lock_timeouts_total") == 0
    assert measured["retention_run_failed"] == 1 and sample(text, "homereach_retention_runs_failed") == 0  # never run is not a failure
    # no ingest source yet and scoring off: each is a gap, not a pass. Lone-worker alerts are measured, and nothing is overdue.
    assert measured["source_freshness_p95"] == 0 and sample(text, "homereach_source_age_seconds") is None
    assert measured["model_abstention_rate"] == measured["model_input_drift_psi"] == 0 and sample(text, "homereach_model_input_psi_max") is None
    assert measured["missed_checkout_alerts"] == 1 and sample(text, "homereach_safety_alerts_overdue") == 0


def test_a_chain_lock_wait_is_exported_and_a_timeout_is_counted_apart_from_the_wait(env):
    sink = env.app.state.audit_sink
    sink._report_lock_wait(0.2, timed_out=False)
    sink._report_lock_wait(3.0, timed_out=True)
    text = scrape(env)
    assert sample(text, "homereach_audit_chain_lock_timeouts_total") == 1
    assert sample(text, "homereach_audit_chain_lock_wait_seconds_count") == 2
    assert sample(text, "homereach_audit_chain_lock_wait_seconds_sum") == pytest.approx(3.2)
    assert sample(text, "homereach_audit_chain_lock_wait_seconds_bucket", le="0.25") == 1  # the short wait, not the timeout
    assert sample(text, "homereach_audit_chain_lock_wait_seconds_bucket", le="3.0") == 2
    assert sample(text, "homereach_sli_measured", sli="audit_chain_lock_timeout") == 1


def test_a_lock_wait_observer_that_fails_does_not_fail_the_append_path(env):
    from homereach.persistence.audit_sink import SqlAuditSink

    sink = SqlAuditSink(b"k", on_lock_wait=lambda *_: (_ for _ in ()).throw(RuntimeError("metrics down")))
    sink._report_lock_wait(0.1, timed_out=True)  # counted nowhere, and not raised


def test_queue_reconciliation_and_source_gauges_report_real_ages(env):
    appt = booked_appointment(env)
    with env.session() as s:
        s.add(M.OutboxEvent(id="ob-old", tenant_id="t1", topic="writeback", idempotency_key="k-old", correlation_id="c", status="pending",
                            available_at=NOW - timedelta(minutes=10), created_at=NOW - timedelta(minutes=30)))
        s.add(M.OutboxEvent(id="ob-later", tenant_id="t1", topic="writeback", idempotency_key="k-later", correlation_id="c",
                            status="pending", available_at=NOW + timedelta(hours=1)))  # waiting out a back-off: not lag
        s.add(M.OutboxEvent(id="ob-dead", tenant_id="t1", topic="writeback", idempotency_key="k-dead", correlation_id="c",
                            status="dead", available_at=NOW - timedelta(days=3)))  # finished (badly): not lag
        s.add(M.IngestCursor(tenant_id="t1", source_system="src-a", cursor="1", updated_at=NOW - timedelta(minutes=20)))
        s.add(M.IngestCursor(tenant_id="t1", source_system="src-b", cursor="1", updated_at=NOW - timedelta(minutes=5)))
        a = s.get(M.Appointment, appt["id"])
        a.state, a.updated_at = "unresolved", NOW - timedelta(hours=2)
        s.commit()
    text = scrape(env)
    assert sample(text, "homereach_queue_oldest_age_seconds") == 600
    assert sample(text, "homereach_outbox_events", status="dead") == 1
    assert sample(text, "homereach_sli_measured", sli="outbox_dead") == 1
    assert sample(text, "homereach_outbox_events", status="pending") >= 2
    assert sample(text, "homereach_unreconciled_reservations") == 1
    assert sample(text, "homereach_source_age_seconds") == 1200  # the worst source, not the average
    assert sample(text, "homereach_sli_measured", sli="source_freshness_p95") == 1


def test_a_pending_identity_review_older_than_a_day_is_counted_and_a_decided_one_is_not(env):
    booked_appointment(env)
    with env.session() as s:
        s.add(M.IdentityReview(id="ir-old", tenant_id="t1", referral_id="S-101", candidate_patient_ref="p", identifier_token="i",
                               demographic_token="d", reason="possible_duplicate", status="pending", created_at=NOW - timedelta(hours=25)))
        s.add(M.IdentityReview(id="ir-new", tenant_id="t1", referral_id="S-101", candidate_patient_ref="p2", identifier_token="i2",
                               demographic_token="d2", reason="possible_duplicate", status="pending", created_at=NOW - timedelta(hours=2)))
        s.add(M.IdentityReview(id="ir-done", tenant_id="t1", referral_id="S-101", candidate_patient_ref="p3", identifier_token="i3",
                               demographic_token="d3", reason="possible_duplicate", status="linked", created_at=NOW - timedelta(days=3)))
        s.commit()
    text = scrape(env)
    assert sample(text, "homereach_identity_reviews_overdue") == 1
    assert sample(text, "homereach_sli_measured", sli="identity_review_overdue") == 1


def _inbound(id_: str, status: str, age: timedelta) -> M.InboundEvent:
    return M.InboundEvent(id=id_, tenant_id="t1", source_system="src", source_ref=id_, source_version=1,
                          event_type="referral.created", payload_hash="ab" * 32, payload={"rejected_keys": ["x"]},
                          status=status, reason="held", cursor="1", received_at=NOW - age)


def test_a_referral_that_has_reached_its_state_timer_is_counted(env):
    env.init()
    with env.session() as s:
        for referral in s.execute(select(M.Referral)).scalars():
            referral.state_entered_at = NOW  # inside every timer, whatever the seed ages were
        hold = s.get(M.Referral, "S-107")
        hold.state, hold.state_entered_at = "on_hold", NOW - timedelta(days=7)  # the 7-day timer, reached: counted
        inside = s.get(M.Referral, "S-101")
        inside.state, inside.state_entered_at = "ready", NOW - timedelta(days=5) + timedelta(seconds=1)  # still inside 5 days
        done = s.get(M.Referral, "S-102")
        done.state, done.state_entered_at = "closed", NOW - timedelta(days=30)  # no timer
        s.commit()
    text = scrape(env)
    assert sample(text, "homereach_referrals_past_sla") == 1
    assert sample(text, "homereach_sli_measured", sli="referral_past_sla") == 1


def test_a_quarantined_inbound_event_older_than_a_day_is_counted_and_a_fresh_one_is_not(env):
    booked_appointment(env)
    with env.session() as s:
        s.add(_inbound("in-old", "quarantined", timedelta(hours=25)))
        s.add(_inbound("in-day", "quarantined", timedelta(hours=24)))  # exactly a day is still inside the step
        s.add(_inbound("in-new", "quarantined", timedelta(hours=2)))
        s.add(_inbound("in-applied", "applied", timedelta(days=3)))
        s.commit()
    text = scrape(env)
    assert sample(text, "homereach_inbound_quarantined_overdue") == 1
    assert sample(text, "homereach_sli_measured", sli="inbound_quarantine_overdue") == 1


def test_a_sign_off_that_lapses_without_a_countersignature_is_counted(env):
    booked_appointment(env)
    digest = "a" * 64
    with env.session() as s:
        s.add(M.AccessAttestation(id="att-lapsed", tenant_id="t1", attested_by="priv-1", attested_at=NOW - timedelta(days=8),
                                  report_digest=digest, counts={}, countersign_required=True))
        s.add(M.AccessAttestation(id="att-open", tenant_id="t1", attested_by="priv-1", attested_at=NOW - timedelta(days=1),
                                  report_digest=digest, counts={}, countersign_required=True))
        s.add(M.AccessAttestation(id="att-done", tenant_id="t1", attested_by="priv-1", attested_at=NOW - timedelta(days=9),
                                  report_digest=digest, counts={}, countersign_required=True, countersigned_by="tadm-1",
                                  countersigned_at=NOW - timedelta(days=8)))
        s.add(M.AccessAttestation(id="att-withdrawn", tenant_id="t1", attested_by="priv-1", attested_at=NOW - timedelta(days=10),
                                  report_digest=digest, counts={}, countersign_required=True, withdrawn_by="tadm-1",
                                  withdrawn_at=NOW - timedelta(days=9)))
        s.add(M.AccessAttestation(id="att-old", tenant_id="t1", attested_by="priv-1", attested_at=NOW - timedelta(days=30),
                                  report_digest=digest, counts={}))  # before dual control: one signature counted
        s.commit()
    text = scrape(env)
    assert sample(text, "homereach_countersignatures_lapsed") == 1
    assert sample(text, "homereach_sli_measured", sli="countersign_lapsed") == 1


def test_a_recent_unresolved_appointment_is_not_yet_counted(env):
    appt = booked_appointment(env)
    with env.session() as s:
        a = s.get(M.Appointment, appt["id"])
        a.state, a.updated_at = "unresolved", NOW - timedelta(minutes=10)
        s.commit()
    assert sample(scrape(env), "homereach_unreconciled_reservations") == 0


def test_a_database_failure_leaves_gauges_absent_not_zero(env):
    booked_appointment(env)
    scrape(env)  # populate once

    def broken(*_a, **_k):
        raise RuntimeError("database down")

    env.app.state.session_factory = broken
    env.app.state.measurements.refresh(force=True)
    text = env.client.get("/metrics", headers=AUTH).text
    assert sample(text, "homereach_queue_oldest_age_seconds") is None
    assert sample(text, "homereach_unreconciled_reservations") is None
    assert sample(text, "homereach_sli_measured", sli="queue_lag") == 0
    assert sample(text, "homereach_sli_measured", sli="outbox_dead") == 0
    assert sample(text, "homereach_sli_measured", sli="identity_review_overdue") == 0
    assert sample(text, "homereach_identity_reviews_overdue") is None
    assert sample(text, "homereach_sli_measured", sli="inbound_quarantine_overdue") == 0
    assert sample(text, "homereach_inbound_quarantined_overdue") is None
    assert sample(text, "homereach_sli_measured", sli="referral_past_sla") == 0
    assert sample(text, "homereach_referrals_past_sla") is None
    assert sample(text, "homereach_sli_measured", sli="countersign_lapsed") == 0
    assert sample(text, "homereach_countersignatures_lapsed") is None
    assert sample(text, "homereach_outbox_events", status="dead") is None
    assert sample(text, "homereach_sli_measured", sli="unreconciled_reservations") == 0
    assert sample(text, "homereach_sli_measured", sli="api_availability") == 1  # this process is answering


def test_database_measurements_are_cached_between_scrapes(env):
    env.init()
    calls = []
    real = env.app.state.session_factory

    def counting(*a, **k):
        calls.append(1)
        return real(*a, **k)

    env.app.state.session_factory = counting
    scrape(env)
    first = len(calls)
    scrape(env)
    scrape(env)
    assert first > 0 and len(calls) == first


# ---- audit chain -------------------------------------------------------------------------------------------------------
def test_audit_chain_verification_is_incremental_with_a_periodic_full_pass(env):
    booked_appointment(env)
    clock = {"t": 1000.0}
    meas = env.app.state.measurements
    meas._mono = lambda: clock["t"]
    text = scrape(env)
    assert sample(text, "homereach_audit_chain_failures") == 0
    verified = sample(text, "homereach_audit_chain_verified_seq")
    assert verified >= 1 and sample(text, "homereach_sli_measured", sli="audit_chain_integrity") == 1

    with env.session() as s:  # new records appended after the checkpoint are verified on the next refresh
        env.app.state.audit_sink.append(s, kind="read", actor="x", tenant="t1", action="a", purpose="treatment", result="allow",
                                        correlation_id="c")
        s.commit()
    clock["t"] += measure.CACHE_SECONDS + 1
    assert sample(scrape(env), "homereach_audit_chain_verified_seq") == verified + 1

    with env.session() as s:  # an edit to an OLD record: the incremental check trusts its checkpoint and does not see it...
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 1).values(actor="mallory"))
        s.commit()
    clock["t"] += measure.CACHE_SECONDS + 1
    assert sample(scrape(env), "homereach_audit_chain_failures") == 0
    # ...the scheduled full pass does, and the failure then stays reported
    clock["t"] += measure.FULL_AUDIT_SECONDS + 1
    assert sample(scrape(env), "homereach_audit_chain_failures") == 1
    with env.session() as s:
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 1).values(actor="coord-1"))
        s.commit()
    clock["t"] += measure.CACHE_SECONDS + 1
    assert sample(scrape(env), "homereach_audit_chain_failures") == 1  # latched until someone has dealt with it and restarted


def test_a_new_record_that_breaks_the_chain_is_caught_at_once(env):
    booked_appointment(env)
    clock = {"t": 1000.0}
    env.app.state.measurements._mono = lambda: clock["t"]
    assert sample(scrape(env), "homereach_audit_chain_failures") == 0
    with env.session() as s:
        last = s.query(M.AuditEventRow).order_by(M.AuditEventRow.seq.desc()).first()
        env.app.state.audit_sink.append(s, kind="read", actor="x", tenant="t1", action="a", purpose="treatment", result="allow",
                                        correlation_id="c")
        s.flush()
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == last.seq + 1).values(actor="mallory"))
        s.commit()
    clock["t"] += measure.CACHE_SECONDS + 1
    assert sample(scrape(env), "homereach_audit_chain_failures") == 1


# ---- scoring outcomes ----------------------------------------------------------------------------------------------------
def test_scoring_requests_are_counted_as_scored_or_abstained():
    e = make_env()
    appt = booked(e)
    assert predict(e, appt["id"]).status_code == 201
    assert predict(e, appt["id"], travel_minutes=10**6).status_code in (400, 422)  # outside the model's validated range
    c = e.app.state.metrics.score_requests
    assert c.value(outcome="scored") == 1 and c.value(outcome="abstained") == 1


def test_a_disabled_model_abstains():
    e = make_env(flag=False)
    e.init()
    r = predict(e, "appt-none")
    assert r.status_code >= 400
    assert e.app.state.metrics.score_requests.value(outcome="abstained") == 1


# ---- logs --------------------------------------------------------------------------------------------------------------------
def _format(**extra) -> dict:
    try:
        raise ValueError("jane.doe@example.org was here")
    except ValueError:
        rec = logging.LogRecord("homereach", logging.ERROR, __file__, 1, "contact jane.doe@example.org now", (), sys.exc_info())
    for k, v in extra.items():
        setattr(rec, k, v)
    return json.loads(JsonFormatter().format(rec))


def test_json_log_lines_are_redacted():
    doc = _format(request_id="req-1", route="/x/{id}", patient_name="Jane Doe", email="jane.doe@example.org", notes="free text")
    assert doc["level"] == "error" and doc["logger"] == "homereach" and doc["request_id"] == "req-1" and doc["route"] == "/x/{id}"
    assert doc["msg"] == "contact [EMAIL] now"
    assert doc["patient_name"] == doc["email"] == doc["notes"] == "[REDACTED]"
    assert doc["exc_type"] == "ValueError" and isinstance(doc["frames"], list)
    assert "jane.doe" not in json.dumps(doc) and "Jane" not in json.dumps(doc)  # neither message, field nor exception text


def test_configure_logging_is_idempotent_and_leaves_text_alone():
    log = logging.getLogger("homereach")
    before, propagate, level = list(log.handlers), log.propagate, log.level
    try:
        configure_logging("text")
        assert log.handlers == before
        configure_logging("json")
        configure_logging("json")
        assert len(log.handlers) == len(before) + 1 and log.propagate is False
        with pytest.raises(ValueError):
            configure_logging("xml")
    finally:
        log.handlers[:] = before
        log.propagate, log.level = propagate, level


# ---- settings ------------------------------------------------------------------------------------------------------------------
def test_metrics_and_log_settings_are_checked_in_production():
    prod().validate_for_production()
    prod(metrics_token="x" * 32).validate_for_production()
    prod(log_format="text").validate_for_production()
    for token in ("short", "dev-only-" + "x" * 40):
        with pytest.raises(RuntimeError, match="HOMEREACH_METRICS_TOKEN"):
            prod(metrics_token=token).validate_for_production()
    with pytest.raises(RuntimeError, match="HOMEREACH_LOG_FORMAT"):
        prod(log_format="xml").validate_for_production()
    assert prod().effective_log_format == "json"
    assert Env().settings.effective_log_format == "text"


# ---- SLI -> metric -> alert -> runbook --------------------------------------------------------------------------------------------
def alert_blocks() -> list[dict]:
    text = (ROOT / "ops" / "alerts.yml").read_text(encoding="utf-8")
    blocks = []
    for chunk in re.split(r"^\s*- alert: ", text, flags=re.M)[1:]:
        blocks.append({
            "alert": chunk.splitlines()[0].strip(),
            "expr": re.search(r"^\s*expr: (.+)$", chunk, re.M).group(1),
            "sli": re.search(r"sli: (\w+)", chunk).group(1),
            "runbook": re.search(r"runbook: (\S+)", chunk).group(1),
            "severity": re.search(r"severity: (\w+)", chunk).group(1),
        })
    return blocks


def test_every_sli_has_a_metric_or_a_stated_gap_a_threshold_a_runbook_and_an_alert():
    names = set(AppMetrics().registry.names())
    assert incomplete() == []
    alerts = alert_blocks()
    assert len({a["alert"] for a in alerts}) == len(alerts)
    for s in SLIS:
        assert (ROOT / s.runbook).is_file(), f"{s.name}: runbook {s.runbook} does not exist"
        if s.name in GAPS:
            assert s.metric == "" and len(GAPS[s.name]) > 20
            assert not [a for a in alerts if a["sli"] == s.name], f"{s.name} is a gap; an alert on nothing would never fire"
            continue
        assert s.metric in names, f"{s.name}: {s.metric} is not exported"
        mine = [a for a in alerts if a["sli"] == s.name]
        assert mine, f"{s.name} has no alert rule"
        assert all(a["runbook"] == s.runbook for a in mine), f"{s.name}: alert and SLI name different runbooks"


def test_alert_rules_only_use_metrics_the_application_exports_and_runbooks_that_exist():
    names = set(AppMetrics().registry.names())
    for a in alert_blocks():
        for metric in re.findall(r"homereach_[a-z_]+", a["expr"]):
            assert re.sub(r"_(bucket|sum|count)$", "", metric) in names or metric in names, f"{a['alert']}: unknown metric {metric}"
        assert (ROOT / a["runbook"]).is_file(), f"{a['alert']}: {a['runbook']} does not exist"
        assert a["severity"] in ("page", "ticket")
        assert a["sli"] in {s.name for s in SLIS} | {"all"}


def test_every_runbook_is_indexed():
    index = (ROOT / "docs" / "runbooks" / "README.md").read_text(encoding="utf-8")
    for p in (ROOT / "docs" / "runbooks").glob("*.md"):
        if p.name != "README.md":
            assert f"]({p.name})" in index, f"{p.name} is not listed in docs/runbooks/README.md"


def booked_appointment(env: Env) -> dict:
    env.init()
    r = env.book("S-101", env.first_slot("S-101", "C-1"))
    assert r.status_code == 202, r.text
    return r.json()["appointment"]
