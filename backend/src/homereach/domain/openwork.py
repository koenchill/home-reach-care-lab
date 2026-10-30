"""Repo-side facts for the ten roadmap rows that had no implementation (OPS-8, OPS-12, INT-1, INT-3, INT-8, GOV-1, GOV-2,
GOV-5, GOV-6, GOV-10).

Each fact says what this repository does and that the human part is still open. Nothing here signs a gate, records an
agreement, applies a cloud plan, accepts a gold set, or records final acceptance.
"""

from __future__ import annotations

from dataclasses import dataclass

CHARTER_OWNER = "Ezra Enchill, percythedragonslayer@gmail.com"

CHARTER_TASKS: tuple[str, ...] = (
    "Booking outcome prediction",
    "Care access worklist",
    "Slot/routing optimization",
    "Referral document extraction",
    "Capacity forecasting",
    "Intervention effectiveness",
    "Care gap closure",
)

# Fields the FHIR-shaped mapper already accepts. They are candidates for a partner field list, not an approved list.
CANDIDATE_FIELDS: tuple[str, ...] = (
    "subject",
    "code",
    "priority",
    "region",
    "language",
    "interpreter_ok",
    "duration_minutes",
    "equipment",
    "requires_authorization",
    "windows",
    "patient_state",
    "sensitivity",
    "authored_on",
)

EXERCISE_STEPS: tuple[str, ...] = (
    "detect",
    "contain",
    "preserve the evidence",
    "read the written notification clocks",
    "restore",
    "record lessons",
)


@dataclass(frozen=True)
class Row:
    id: str
    repo_does: str
    stays_open: str


ROWS: tuple[Row, ...] = (
    Row(
        "OPS-8",
        "A staging plan names a private network, TLS, an edge WAF, a managed secret store, a private PostgreSQL database "
        "in East US, a recovery copy in West US, redacted logs, and containers.",
        "The plan is not reviewed and not applied. No subscription exists. Staging does not stand up from this repository.",
    ),
    Row(
        "OPS-12",
        "An incident exercise has six steps a person would walk. The service can read them.",
        "The exercise has not been run. No finding is closed. H7.1 stays open.",
    ),
    Row(
        "INT-1",
        "The fields the FHIR-shaped mapper already accepts are listed as candidates. Ingest stores a partner field "
        "only when the permitted list names it, and that list is empty.",
        "No agreement is signed and the permitted field list is empty. This list does not approve a field.",
    ),
    Row(
        "INT-3",
        "HL7 v2 and X12 text is refused. The reply names the family and returns no fields.",
        "No partner has supplied a message type, so no dialect is built. An unknown segment is not guessed.",
    ),
    Row(
        "INT-8",
        "A rules extractor and a fictional gold set produce a report. The report says it is not accepted.",
        "No person has accepted the accuracy. No OCR provider is connected.",
    ),
    Row(
        "GOV-1",
        "The seven charter tasks are readable, and Ezra Enchill, percythedragonslayer@gmail.com, owns each one.",
        "Intended use for real patients is not approved. Care-gap measures stay draft_needs_owner.",
    ),
    Row(
        "GOV-2",
        "EVV stays off. A caller-supplied confirmation does not switch it on. Booking and reschedule refuse a minor "
        "or a proxy. A closed-referral period longer than 2192 days is refused. Payer mix, minors, and proxy scope "
        "are unset.",
        "Those decisions are not recorded. Retention is not lengthened.",
    ),
    Row(
        "GOV-5",
        "Metric definitions run on synthetic facts. The baseline quarter is recorded as not captured.",
        "The synthetic reference is not a baseline. Subgroup attributes beyond language and region are not approved.",
    ),
    Row(
        "GOV-6",
        "Production refuses to start with score display set to display.",
        "The FDA CDS review is not signed. This service cannot record that signature. Display stays shadow.",
    ),
    Row(
        "GOV-10",
        "The working targets are 1 hour, 4 hours, and 10 requests per second.",
        "Those targets are not accepted. Final acceptance is not given. No drill has met the hours.",
    ),
)


def production_display_problem(mode: str) -> str | None:
    """Production may not show scores while H0.6 is unsigned. The signature is not something this service stores."""
    if mode == "shadow":
        return None
    return (
        "production keeps score display in shadow until the FDA CDS review is signed (H0.6). "
        "This service cannot record that signature."
    )


def charter() -> dict:
    return {
        "intended_use_approved": False,
        "tasks": [{"task": name, "owner": CHARTER_OWNER} for name in CHARTER_TASKS],
    }


def partner() -> dict:
    return {
        "agreement_signed": False,
        "permitted_fields": [],
        "candidates": list(CANDIDATE_FIELDS),
        "approved": False,
    }


def exercise() -> dict:
    return {"run": False, "findings_closed": 0, "h71_closed": False, "steps": list(EXERCISE_STEPS)}


def scope() -> dict:
    return {
        "payer_mix": None,
        "evv_switched_on": False,
        "minors": None,
        "proxy_scope": None,
        "retention_longer_than_working": None,
    }


def baseline() -> dict:
    return {"captured": False, "reference": "synthetic", "subgroup_attributes_approved": False}


def sizing() -> dict:
    from homereach.domain.degraded import recovery_targets

    targets = recovery_targets()
    return {**targets, "accepted": False, "final_acceptance": False}


def regulatory() -> dict:
    return {"answered": False, "scores_may_be_shown": False, "production_display": "shadow"}


def view() -> dict:
    """What staff read. Every row is open. The nested objects are the facts the tests lock."""
    rows = [
        {"id": r.id, "repo_does": r.repo_does, "stays_open": r.stays_open, "status": "open"} for r in ROWS
    ]
    return {
        "open_count": len(rows),
        "signed_count": 0,
        "rows": rows,
        "exercise": exercise(),
        "partner": partner(),
        "charter": charter(),
        "scope": scope(),
        "baseline": baseline(),
        "regulatory": regulatory(),
        "sizing": sizing(),
    }
