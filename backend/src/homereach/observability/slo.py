"""SLI/alert ownership registry (doc section 18). Targets are UNMEASURED proposals to be accepted by operations (H0.8).
Every SLI names its calculation window, alert threshold, primary/backup responder, ack/escalation clocks and runbook, and (OPS-5)
the metric that measures it or the reason it cannot yet be measured. `ops/alerts.yml` turns the thresholds into alert rules."""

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
    metric: str = ""  # the exported metric this SLI is computed from
    gap: str = ""  # when metric is empty: why this SLI cannot be measured yet. Never both, never neither.


SLIS: tuple[Sli, ...] = (
    Sli("api_availability", "Successful non-5xx API responses / all", "30d rolling", ">= 99.9%", "burn rate > 2x over 1h", "platform_oncall", "platform_lead", 5, 15, "docs/runbooks/api-availability.md", "homereach_http_requests_total"),
    Sli("api_latency_p95", "p95 latency of metadata endpoints", "5m", "< 500 ms", "> 500 ms for 10m", "platform_oncall", "platform_lead", 15, 30, "docs/runbooks/api-latency.md", "homereach_http_request_duration_seconds"),
    Sli("source_freshness_p95", "p95 age of newest ingested source event", "15m", "< 15 min", "> 15 min for 15m", "integration_oncall", "platform_lead", 15, 30, "docs/runbooks/source-freshness.md", "homereach_source_age_seconds"),
    Sli("queue_lag", "Oldest outbox/job age", "5m", "< 5 min", "> 5 min", "integration_oncall", "platform_lead", 10, 20, "docs/runbooks/queue-lag.md", "homereach_queue_oldest_age_seconds"),
    Sli("outbox_dead", "Outbox events that exhausted retries and will not be sent again", "5m", "0", "> 0", "integration_oncall", "platform_lead", 60, 240, "docs/runbooks/queue-lag.md", "homereach_outbox_events"),
    Sli("unreconciled_reservations", "Reservations in reconciling > 1h", "1h", "0", "> 0", "scheduling_oncall", "operations_lead", 15, 30, "docs/runbooks/reconciliation.md", "homereach_unreconciled_reservations"),
    Sli("identity_review_overdue", "Identity reviews still pending more than 24 hours after they opened", "1h", "0", "> 0", "reconciliation_owner", "operations_leader", 60, 240, "docs/runbooks/reconciliation.md", "homereach_identity_reviews_overdue"),
    Sli("inbound_quarantine_overdue", "Quarantined inbound events older than 24 hours", "1h", "0", "> 0", "reconciliation_owner", "operations_leader", 60, 240, "docs/runbooks/reconciliation.md", "homereach_inbound_quarantined_overdue"),
    Sli("referral_past_sla", "Referrals that have reached the timer for their current state", "1h", "0", "> 0", "operations_leader", "scheduling_oncall", 60, 240, "docs/runbooks/referral-sla.md", "homereach_referrals_past_sla"),
    Sli("missed_checkout_alerts", "Safety alerts unacknowledged beyond primary window", "5m", "0", "> 0", "on_call_supervisor", "operations_leader", 5, 10, "docs/runbooks/lone-worker.md", "homereach_safety_alerts_overdue"),
    Sli("model_abstention_rate", "Abstentions / scoring requests", "1d", "< 10%", "> 15% for 1d", "applied_scientist", "ml_engineer", 60, 240, "docs/runbooks/model-monitoring.md", "homereach_score_requests_total"),
    Sli("model_input_drift_psi", "Max feature PSI vs training", "1d", "< 0.2", ">= 0.2", "applied_scientist", "ml_engineer", 60, 240, "docs/runbooks/model-monitoring.md", "homereach_model_input_psi_max"),
    Sli("audit_chain_integrity", "Audit hash-chain verification failures", "1h", "0", "> 0", "security_oncall", "privacy_officer", 5, 15, "docs/runbooks/audit-integrity.md", "homereach_audit_chain_failures"),
    Sli("audit_chain_lock_timeout", "Requests refused because the audit-chain lock was not free within 3 seconds", "10m", "0", "> 0", "platform_oncall", "security_oncall", 60, 480, "docs/runbooks/audit-integrity.md", "homereach_audit_chain_lock_timeouts_total"),
    Sli("break_glass_review_overdue", "Emergency-access grants not reviewed by their due date (72 h after they end)", "1h", "0", "> 0", "privacy_officer", "tenant_admin", 60, 480, "docs/runbooks/break-glass.md", "homereach_break_glass_reviews_overdue"),
    Sli("suspension_unconfirmed_overdue", "Suspensions not confirmed by a person in the other access role within 72 hours", "1h", "0", "> 0", "privacy_officer", "tenant_admin", 60, 480, "docs/runbooks/access-confirmation.md", "homereach_suspensions_unconfirmed_overdue"),
    Sli("countersign_lapsed", "Access-review sign-offs that reached 7 days with no countersignature and no withdrawal", "1h", "0", "> 0", "privacy_officer", "tenant_admin", 60, 480, "docs/runbooks/access-confirmation.md", "homereach_countersignatures_lapsed"),
    Sli("retention_run_failed", "Tenants whose latest retention purge was refused or failed", "1h", "0", "> 0", "privacy_officer", "platform_oncall", 60, 480, "docs/runbooks/retention-purge.md", "homereach_retention_runs_failed"),
    Sli("recovery_epoch_behind", "Database recovery epoch lower than the deployment has used (a restore not yet fenced)", "5m", "0", "> 0", "platform_admin", "operations_leader", 15, 60, "docs/runbooks/backup-restore.md", "homereach_recovery_epoch_behind"),
)

# SLIs the application cannot measure today, with the reason. They are exported as `homereach_sli_measured{sli="..."} 0`.
GAPS: dict[str, str] = {s.name: s.gap for s in SLIS if s.gap}


def incomplete() -> list[str]:
    bad = []
    for s in SLIS:
        if not all([s.window, s.target, s.alert_threshold, s.primary, s.backup, s.runbook]) or s.ack_minutes <= 0 or s.escalate_minutes <= s.ack_minutes:
            bad.append(s.name)
        elif bool(s.metric) == bool(s.gap):  # exactly one of "how it is measured" or "why it is not"
            bad.append(s.name)
    return bad
