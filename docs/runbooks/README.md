# Runbooks

Operational procedures for the HomeReach Care Lab. Every runbook is a **draft until a named owner approves it and a drill has
been run** (see `../human-gates.md`: H2.2 restore drill, H4.1 downtime drill, H7.1 incident exercise). Nothing here has been
exercised against a real environment.

| Runbook | Covers | Appendix A gap |
| --- | --- | --- |
| [breach-response.md](breach-response.md) | Suspected exposure of protected data | #8 |
| [downtime.md](downtime.md) | Application unavailable; paper/phone fallback and back-entry | #10, #22 |
| [lone-worker.md](lone-worker.md) | Missed safety check-in escalation | #10, #39 |
| [reconciliation.md](reconciliation.md) | Counts mismatch, pending bookings, identity reviews | #24, #33 |
| [backup-restore.md](backup-restore.md) | Restore, recovery fencing, RPO/RTO | #22, #41 |
| [key-rotation.md](key-rotation.md) | Planned and emergency rotation of signing keys | #43 |
| [model-rollback.md](model-rollback.md) | Turn scoring off or back to shadow | #18, #37 |
| [degraded-modes.md](degraded-modes.md) | What to do per failed dependency | #22 |

The machine-readable version of the degraded-mode table is served at `GET /api/v1/system/degraded-modes` and generated from
`backend/src/homereach/domain/degraded.py`; a test fails if any dependency lacks a complete entry.

All role names below are placeholders for accountable roles, not people. Real contacts, on-call rotas, and regulatory
deadlines must be filled in by the owner and checked by compliance/legal (H0.2, H0.3).
