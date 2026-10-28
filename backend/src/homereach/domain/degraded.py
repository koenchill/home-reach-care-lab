"""Degraded-mode catalog (gap #22): for each dependency, what keeps working, what stops, what staff are told, who owns recovery,
and what must NEVER happen while degraded. Static and reviewable; `GET /api/v1/system/degraded-modes` serves it and tests
assert every dependency has a complete entry."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class DegradedMode:
    dependency: str
    condition: str
    continues: tuple[str, ...]
    stops: tuple[str, ...]
    staff_message: str
    owner_role: str
    recovery_check: str
    never: tuple[str, ...]


CATALOG: tuple[DegradedMode, ...] = (
    DegradedMode(
        "source_system", "inbound feed unavailable or delayed",
        ("viewing existing referrals", "scheduling from current data", "downtime export"),
        ("new referrals appearing", "source corrections arriving"),
        "Referral data may be out of date. New or changed referrals will appear after the feed recovers.",
        "operations_leader", "ingest cursor advances and the counts reconciliation report matches",
        ("treat a stale referral as current for readiness after a verification expires", "advance the ingest cursor without persisting the batch"),
    ),
    DegradedMode(
        "scheduler", "writeback to the authoritative scheduler failing",
        ("proposals", "pending reservations held locally", "downtime export"),
        ("source confirmation of new bookings",),
        "Bookings are pending until the scheduling system acknowledges them. Use the downtime schedule for today's visits.",
        "reconciliation_owner", "outbox drains; no appointment remains pending or unresolved without a finding",
        ("show a pending booking as confirmed", "release held capacity without source reconciliation", "retry a timeout without its idempotency key"),
    ),
    DegradedMode(
        "scoring", "model unavailable, expired, failed verification or display switched to shadow",
        ("every operational workflow", "queue order (it never used scores)"),
        ("support-score display", "new score creation"),
        "Support scores are unavailable. Continue with the standard process.",
        "applied_scientist", "model artifact verifies, golden vectors pass, drift is not at action level",
        ("substitute another model or a heuristic score", "block, delay or reorder care because a score is missing", "show a stale score"),
    ),
    DegradedMode(
        "notifications", "outbound messaging provider unavailable",
        ("scheduling", "visits", "manual outreach by staff"),
        ("automated reminders",),
        "Automated reminders are paused. Contact patients directly where a visit is within 24 hours.",
        "operations_leader", "provider health check passes and the queued reminders respect quiet hours and consent on send",
        ("send queued messages in bulk after recovery outside quiet hours", "retry beyond the maximum attempts"),
    ),
    DegradedMode(
        "primary_database", "primary database unavailable",
        ("downtime export previously generated", "phone and paper check-in"),
        ("all application writes and reads",),
        "The system is unavailable. Use the printed downtime schedule and back-enter visits after recovery.",
        "platform_admin", "restore verified against the audit chain; recovery fencing token advanced before workers restart",
        ("accept writes on a stale replica", "start workers before the fencing token advances"),
    ),
    DegradedMode(
        "identity_provider", "sign-in provider unavailable",
        ("already-authenticated sessions until expiry",),
        ("new sign-ins",),
        "Sign-in is unavailable. Existing sessions continue until they expire.",
        "platform_admin", "provider health and a test sign-in succeed; revoked sessions remain revoked",
        ("fall back to shared or local accounts", "extend session lifetime to cover the outage"),
    ),
    DegradedMode(
        "evidence_store", "document/evidence store unavailable",
        ("scheduling of already-verified referrals",),
        ("recording new verification evidence",),
        "Evidence cannot be saved right now. Verifications cannot be completed until it recovers.",
        "operations_leader", "evidence write and hash read-back succeed",
        ("mark a verification complete without stored evidence",),
    ),
    DegradedMode(
        "analytics_warehouse", "analytics store or feature pipeline delayed",
        ("every operational workflow",),
        ("monitoring windows", "new score inputs"),
        "Monitoring data is delayed; no operational action is affected.",
        "applied_scientist", "monitoring windows meet their minimum sample again",
        ("report drift as stable while data is insufficient",),
    ),
)


def catalog() -> list[dict]:
    return [asdict(m) for m in CATALOG]


def recovery_targets() -> dict:
    """Working targets from the owner record. No drill has met them, so `met` stays false (H0.8, H2.2)."""
    return {"rpo_hours": 1, "rto_hours": 4, "pilot_requests_per_second": 10, "met": False}
