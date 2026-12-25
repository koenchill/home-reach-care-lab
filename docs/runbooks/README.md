# Runbooks

Operational procedures for the Apt Referral Platform. Every runbook is a **draft until a named owner approves it and a drill has
been run** (see `../human-gates.md`: H2.2 restore drill, H4.1 downtime drill, H7.1 incident exercise). Nothing here has been
exercised against a real environment.

| Runbook | Covers | Appendix A gap |
| --- | --- | --- |
| [breach-response.md](breach-response.md) | Suspected exposure of protected data | #8 |
| [downtime.md](downtime.md) | Application unavailable; paper/phone fallback and back-entry | #10, #22 |
| [lone-worker.md](lone-worker.md) | Missed safety check-in escalation | #10, #39 |
| [reconciliation.md](reconciliation.md) | Counts mismatch, pending bookings, identity reviews, quarantined inbound events. Alerts `IdentityReviewOverdue` and `InboundQuarantineOverdue` (each waiting more than 24 hours) | #24, #33 |
| [referral-sla.md](referral-sla.md) | Alert `ReferralPastSla`: a referral has reached the existing timer for its state. The workspace lists the same referrals | OPS-5 (no Appendix A gap) |
| [backup-restore.md](backup-restore.md) | Restore, recovery fencing, RPO/RTO | #22, #41 |
| [key-rotation.md](key-rotation.md) | Planned and emergency rotation of signing keys | #43 |
| [model-rollback.md](model-rollback.md) | Turn scoring off or back to shadow | #18, #37 |
| [degraded-modes.md](degraded-modes.md) | What to do per failed dependency | #22 |
| [api-availability.md](api-availability.md) | Alert `ApiAvailabilityBurn`: 5xx responses | OPS-5 (no Appendix A gap) |
| [api-latency.md](api-latency.md) | Alert `ApiLatencyHigh`: slow responses | OPS-5 (no Appendix A gap) |
| [source-freshness.md](source-freshness.md) | Alert `SourceStale`: ingest has stopped advancing | OPS-5 (no Appendix A gap) |
| [queue-lag.md](queue-lag.md) | Alerts `QueueLagHigh` (events waiting) and `OutboxDead` (retries exhausted) | OPS-5 (no Appendix A gap) |
| [model-monitoring.md](model-monitoring.md) | Alerts for abstention rate and input drift | OPS-5 (no Appendix A gap) |
| [break-glass.md](break-glass.md) | Emergency access taken, and its mandatory review | ID-4 (no Appendix A gap) |
| [access-confirmation.md](access-confirmation.md) | Alert `SuspensionUnconfirmed`: a suspension not confirmed by the other access role; a sign-off waiting for its second signature | ID-4 (no Appendix A gap) |
| [retention-purge.md](retention-purge.md) | Scheduled retention purge: dry run, approved execution, legal holds | OPS-6, #24 |
| [audit-integrity.md](audit-integrity.md) | Alert `AuditChainBroken`: the audit chain fails verification | OPS-5 (no Appendix A gap) |
| [staging-signin-drill.md](staging-signin-drill.md) | First real sign-in and renewal against the chosen identity provider | ID-1, H2.1 (no Appendix A gap) |

The machine-readable version of the degraded-mode table is served at `GET /api/v1/system/degraded-modes` and generated from
`backend/src/homereach/domain/degraded.py`; a test fails if any dependency lacks a complete entry.

All role names below are placeholders for accountable roles, not people. The federal breach-notification floors are recorded as
unreviewed working rules in `../governance/owner-decisions.md`. The incident response owner is Ezra Enchill, recorded 2026-10-28.
The privacy officer is not named. Any shorter state or contract clock, and the on-call rota, are still open. H0.3 is complete for the incident response owner. Compliance/legal still has to
review them.
