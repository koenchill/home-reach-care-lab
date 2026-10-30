"""The eight decisions to start (`docs/governance/first-eight.md`).

The document is the list. This module repeats each row so the API and the staff page can read it, and so a test can refuse a
drift between the two. Nothing here performs the action. `is_signed` stays false. A signature is a named person and a date in
`docs/human-gates.md`, not a request to this service.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Packet:
    order: int
    gates: str
    who: str
    action: str
    written: str
    held: str


PACKETS: tuple[Packet, ...] = (
    Packet(
        1,
        "H0.3, H2.1",
        "Platform + privacy/security",
        "Sign the Microsoft business associate agreement. Create the Azure subscription in East US with the recovery "
        "copy in West US. Connect an Entra tenant and keep its tenant id outside this repository.",
        "Azure East US, West US, and Entra ID are the selected names.",
        "No agreement is signed. No subscription exists. No tenant id exists. This list does not create an account.",
    ),
    Packet(
        2,
        "H0.3",
        "Privacy/security",
        "Name the incident owner and a real privacy officer. Write those names in the status record with a date. "
        "priv-1 and tadm-1 are synthetic subject ids, not those people.",
        "The federal breach clocks are written. The synthetic subjects are priv-1 and tadm-1. On 2026-10-28 "
        "Ezra Enchill, percythedragonslayer@gmail.com, was recorded as the incident response owner.",
        "The privacy officer is not named and has not reviewed the clocks. This list does not name that officer.",
    ),
    Packet(
        3,
        "H0.1",
        "Process/product lead + clinical lead",
        "Fill the decision charter with an owner for each task, including care-gap measures and monitoring thresholds, "
        "and record the intended use.",
        "The charter names Ezra Enchill, percythedragonslayer@gmail.com, on every task, and records the only action a "
        "prediction may trigger.",
        "Care-gap measures stay draft_needs_owner. This list does not approve an intended use for real patients. "
        "Monitoring thresholds stay unsigned.",
    ),
    Packet(
        4,
        "H0.2",
        "Compliance/legal",
        "Decide the payer mix, whether EVV applies, the scope for minors and proxies, and whether any state needs "
        "retention longer than 2192 days.",
        "EVV stays off, and a caller-supplied confirmation does not switch it on. Booking and reschedule refuse a "
        "minor or a proxy. A closed-referral period longer than 2192 days is refused.",
        "Payer mix, minors, and proxy scope are not decided. This list does not lengthen retention.",
    ),
    Packet(
        5,
        "INT-1, H3.1",
        "Data steward + source owner",
        "Choose the source partner, approve the permitted field list, and sign the agreement. Then sign the daily counts.",
        "This service's daily counts are on the reconciliation page and say the source owner has not signed. A "
        "partner field is stored only when the permitted list names it, and that list is empty. The adapter in tests "
        "is a fake.",
        "No partner and no field list. No source owner has signed the counts. This list does not connect a source.",
    ),
    Packet(
        6,
        "OPS-11",
        "Repository owner",
        "Add a second reviewer on the repository. Then raise required approvals above zero. Cut a release tag only as "
        "a separate decision.",
        "Branch protection requires the six checks and includes administrators. Required approvals are 0.",
        "This list does not add a person and does not raise the approval count. No release tag is cut.",
    ),
    Packet(
        7,
        "H4.1",
        "Clinical lead + field clinician representative",
        "Accept the clinical workflow that is already on the screens. Run the downtime drill and the lone-worker drill "
        "and attach the results to the runbooks.",
        "Referral, visit, safety, reconciliation, and outcome screens run on synthetic data.",
        "The workflow is not accepted. No drill result is attached. This list is not that acceptance.",
    ),
    Packet(
        8,
        "H0.8",
        "Platform operations",
        "Accept 1 hour, 4 hours, and 10 requests per second as the pass or fail line for a later drill and a later "
        "load run. Write the acceptance in the status record.",
        "Those three numbers are the working targets. The restore rehearsal in CI does not measure them.",
        "The hours are not accepted. No drill has met them. This list does not record a capacity result.",
    ),
)

BY_ORDER: dict[int, Packet] = {p.order: p for p in PACKETS}


def is_signed(order: int) -> bool:
    """False for every packet. The human-gates document is the only record of a signature."""
    if order not in BY_ORDER:
        raise KeyError(order)
    return False


def view() -> dict:
    """What staff read. `signed_count` is 0 because `is_signed` is false for every row."""
    packets = [
        {
            "order": p.order,
            "gates": p.gates,
            "who": p.who,
            "action": p.action,
            "written": p.written,
            "held": p.held,
            "status": "open",
        }
        for p in PACKETS
    ]
    signed = sum(1 for p in PACKETS if is_signed(p.order))
    return {"open_count": len(packets) - signed, "signed_count": signed, "packets": packets}
