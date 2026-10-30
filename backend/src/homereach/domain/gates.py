"""The eighteen human gates (`docs/human-gates.md`).

The document is the status record. This module repeats each row so the API and the staff page can read it, and so a test
can refuse a drift between the two. A signature is a named person and a date in that document, not a request to this service.
H0.1 and H0.3 are the signed rows.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Gate:
    id: str
    title: str
    phase: str
    accountable_role: str
    code_ready: str  # what this repository already does for the decision
    held: str  # what stays refused while the document row is Open


GATES: tuple[Gate, ...] = (
    Gate(
        "H0.1", "Decision charter, intended use, decision owners", "0",
        "Process/product lead + clinical lead",
        "The charter names Ezra Enchill, percythedragonslayer@gmail.com, on every task. Care-gap measures stay "
        "draft_needs_owner.",
        "This signature names the charter owner. It does not approve an intended use for real patients or adopt a licensed "
        "care-gap measure.",
    ),
    Gate(
        "H0.2", "Payer mix, EVV applicability, minors/proxy scope", "0", "Compliance/legal",
        "EVV stays off. A caller-supplied confirmation does not switch it on. Booking and reschedule refuse a minor or a "
        "proxy. A closed-referral period longer than 2192 days is refused.",
        "Payer mix, minors, and proxy scope are not decided. A longer retention period for one state is not recorded here.",
    ),
    Gate(
        "H0.3", "Source partner selected; data permissions and BAAs", "0", "Data steward + privacy/security",
        "The subprocessor register names Azure East US and Microsoft Entra ID. Working retention periods apply when the "
        "setting is unset. On 2026-10-28 Ezra Enchill, percythedragonslayer@gmail.com, was recorded as the incident "
        "response owner.",
        "This signature records the incident response owner. It does not sign an agreement, create an account, select a "
        "source partner, or name a privacy officer.",
    ),
    Gate(
        "H0.4", "One quarter of baseline metrics captured", "0", "Operations + applied scientist",
        "Metric numerators, denominators, and windows are defined and computed on synthetic data.",
        "No baseline quarter has been captured. The synthetic reference is not a baseline.",
    ),
    Gate(
        "H0.5", "Subgroup attribute approval", "0", "Privacy + clinical lead",
        "The model card can carry a subgroup list. The synthetic report uses language and region.",
        "Further attributes are not approved. This list does not add any.",
    ),
    Gate(
        "H0.6", "FDA CDS intended-use review (Jan 2026 guidance)", "0 / 5 / 7", "Regulatory/legal",
        "Score display defaults to shadow. Production refuses an unapproved model.",
        "Whether a score may be shown is not decided. This list does not turn display on.",
    ),
    Gate(
        "H0.7", "Supported locales and translation owner", "0", "Product + clinical lead",
        "The interface text is externalized. Only English is shipped.",
        "No locale list and no translation owner. Machine translation is not shipped.",
    ),
    Gate(
        "H0.8", "RPO/RTO and sizing acceptance", "0", "Platform operations",
        "The working targets are 1 hour and 4 hours. The load harness exists. The pilot cap is 10 requests per second.",
        "Those hours and that cap are not accepted. No capacity result is recorded.",
    ),
    Gate(
        "H1.1", "Live prototype review (Appendix A #31)", "1", "Reviewer with account/screenshots",
        "The service that runs here is the synthetic prototype.",
        "No reviewer has signed a live review. This list is not that review.",
    ),
    Gate(
        "H2.1", "Real OIDC IdP, cloud accounts, KMS, BAAs for hosting", "2", "Platform + privacy/security",
        "OIDC with PKCE is tested against a mock provider. Production refuses the development token. Keys come from "
        "mounted files.",
        "No tenant is connected, no cloud account exists, and no business associate agreement is signed.",
    ),
    Gate(
        "H2.2", "Restore drill meeting agreed RPO/RTO", "2 / 7", "Platform operations",
        "An older restored epoch is detected from the floor, process memory, and the high-water file. A rehearsal runs "
        "in CI.",
        "The rehearsal is not a drill in the target environment and does not meet an RPO or an RTO.",
    ),
    Gate(
        "H3.1", "Source-owner sign-off on counts and outcome linkage", "3", "Source owner",
        "The reconciliation report shows this service's counts, says the source owner has not signed, and limits outcome "
        "linkage to this service. The source adapter is a fake. A partner field is stored only when the permitted list "
        "names it, and that list is empty.",
        "No source owner has signed the counts. Outcome linkage to a real source is not built.",
    ),
    Gate(
        "H4.1", "Accepted clinical workflow; downtime drill", "4",
        "Clinical lead + field clinician representative",
        "Staff can run the referral workflow, including reschedule and reconciliation resolve. Offline visits are "
        "session-only. A delivered notice is not an acknowledgement.",
        "The workflow is not accepted. A downtime drill and a lone-worker drill are not recorded. A store that survives "
        "a reload is not built.",
    ),
    Gate(
        "H4.2", "Authoritative scheduler / EVV aggregator write access", "4", "Source owner + compliance",
        "Writeback is tested against a fake scheduler. The worker stores hashed evidence in this database.",
        "Real write access is not granted. A pending reservation is not a confirmed visit.",
    ),
    Gate(
        "H5.1", "Independent deployment recommendation; model approval", "5",
        "Independent reviewer (not model author)",
        "The release pipeline verifies signatures. Production refuses the development key and every unapproved model. "
        "Staff can read the evaluation summary and the monitoring report.",
        "No independent reviewer has approved a model. Thresholds are unsigned. Display stays off.",
    ),
    Gate(
        "H6.1", "Ethics (QI vs. research) determination", "6", "IRB or designated reviewer",
        "Starting an experiment requires an approval reference. Staff can read an experiment and calculate a sample size.",
        "No ethics determination is recorded. A reference on a row is not this determination. This list does not start "
        "an experiment.",
    ),
    Gate(
        "H6.2", "Power calculation sign-off; pilot launch", "6", "Statistician",
        "The sample-size calculation is available to staff.",
        "No statistician has signed it. The pilot is not launched.",
    ),
    Gate(
        "H7.1", "Penetration test, incident exercise, final acceptance", "7",
        "Security + clinical + engineering + product",
        "Runbooks for breach response and the incident steps exist.",
        "No penetration test and no incident exercise are recorded. Final acceptance is not given.",
    ),
)

BY_ID: dict[str, Gate] = {g.id: g for g in GATES}

# The Status column in docs/human-gates.md. A signature is a name and a date, nothing else.
SIGNED: dict[str, tuple[str, str]] = {
    "H0.1": ("Ezra Enchill", "2026-10-28"),
    "H0.3": ("Ezra Enchill", "2026-10-28"),
}


def is_signed(gate_id: str) -> bool:
    """True only when the document names an approver and a date for that gate."""
    if gate_id not in BY_ID:
        raise KeyError(gate_id)
    return gate_id in SIGNED


def status_label(gate_id: str) -> str:
    signed = SIGNED.get(gate_id)
    if signed is None:
        return "open"
    name, day = signed
    return f"Complete, {name}, {day}"


def view() -> dict:
    """What staff read. Two rows are signed. The other sixteen stay open."""
    gates = [
        {
            "id": g.id,
            "title": g.title,
            "phase": g.phase,
            "accountable_role": g.accountable_role,
            "status": status_label(g.id),
            "code_ready": g.code_ready,
            "held": g.held,
        }
        for g in GATES
    ]
    signed = sum(1 for g in GATES if is_signed(g.id))
    return {"open_count": len(gates) - signed, "signed_count": signed, "gates": gates}
