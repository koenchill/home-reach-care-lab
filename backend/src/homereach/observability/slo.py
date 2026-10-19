"""SLI/alert ownership registry (doc section 18). Targets are UNMEASURED proposals to be accepted by operations (H0.8).
Every SLI names its calculation window, alert threshold, primary/backup responder, ack/escalation clocks and runbook."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Sli:
    name: str
    description: str
    window: str
    target: str
    alert_threshold: str
    primary: str
    backup: str
    ack_minutes: int
    escalate_minutes: int
    runbook: str


SLIS: tuple[Sli, ...] = (
    Sli("api_availability", "Successful non-5xx API responses / all", "30d rolling", ">= 99.9%", "burn rate > 2x over 1h", "platform_oncall", "platform_lead", 5, 15, "docs/runbooks/api-availability.md"),
    Sli("api_latency_p95", "p95 latency of metadata endpoints", "5m", "< 500 ms", "> 500 ms for 10m", "platform_oncall", "platform_lead", 15, 30, "docs/runbooks/api-latency.md"),
    Sli("source_freshness_p95", "p95 age of newest ingested source event", "15m", "< 15 min", "> 15 min for 15m", "integration_oncall", "platform_lead", 15, 30, "docs/runbooks/source-freshness.md"),
    Sli("queue_lag", "Oldest outbox/job age", "5m", "< 5 min", "> 5 min", "integration_oncall", "platform_lead", 10, 20, "docs/runbooks/queue-lag.md"),
    Sli("unreconciled_reservations", "Reservations in reconciling > 1h", "1h", "0", "> 0", "scheduling_oncall", "operations_lead", 15, 30, "docs/runbooks/reconciliation.md"),
    Sli("missed_checkout_alerts", "Safety alerts unacknowledged beyond primary window", "5m", "0", "> 0", "on_call_supervisor", "on_call_backup", 5, 10, "docs/runbooks/lone-worker.md"),
    Sli("model_abstention_rate", "Abstentions / scoring requests", "1d", "< 10%", "> 15% for 1d", "applied_scientist", "ml_engineer", 60, 240, "docs/runbooks/model-monitoring.md"),
    Sli("model_input_drift_psi", "Max feature PSI vs training", "1d", "< 0.2", ">= 0.2", "applied_scientist", "ml_engineer", 60, 240, "docs/runbooks/model-monitoring.md"),
    Sli("audit_chain_integrity", "Audit hash-chain verification failures", "1h", "0", "> 0", "security_oncall", "privacy_officer", 5, 15, "docs/runbooks/audit-integrity.md"),
)


def incomplete() -> list[str]:
    bad = []
    for s in SLIS:
        if not all([s.window, s.target, s.alert_threshold, s.primary, s.backup, s.runbook]) or s.ack_minutes <= 0 or s.escalate_minutes <= s.ack_minutes:
            bad.append(s.name)
    return bad
