"""Clinical-review protocol and representative authority (doc section 8, gap #34, F10).

Triggers are non-diagnostic. Operations roles cannot clear clinical holds; a model score can neither clear nor create one.
Patient preference, permission to contact, agreement to service and legal authority to act are SEPARATE facts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from . import roles as R
from .errors import DomainError, ProblemCode

NON_DIAGNOSTIC_TRIGGERS = frozenset(
    {
        "conflicting_orders",
        "order_scope_unclear",
        "source_contradiction",
        "eligibility_exception",
        "safety_flag_from_source",
        "interpreter_clinical_need_unclear",
        "expired_proxy_authority",
    }
)
ALLOWED_DISPOSITIONS = frozenset({"cleared", "hold_continued", "return_to_source", "close_referral"})
REVIEW_CLOCK = timedelta(hours=24)
ESCALATION_OWNER = R.CLINICAL_REVIEWER


@dataclass
class ClinicalReviewTask:
    referral_id: str
    trigger: str
    opened_at: datetime
    due_at: datetime
    escalation_owner: str = ESCALATION_OWNER
    disposition: str | None = None
    reviewer_id: str | None = None
    rationale: str | None = None
    evidence_ref: str | None = None

    def overdue(self, now: datetime) -> bool:
        return self.disposition is None and now >= self.due_at


def open_review(referral_id: str, trigger: str, now: datetime, source: str = "rule") -> ClinicalReviewTask:
    if trigger not in NON_DIAGNOSTIC_TRIGGERS or source == "model_score":
        raise DomainError(
            ProblemCode.VALIDATION_ERROR,
            "review triggers must be approved non-diagnostic rules; scores cannot create holds",
        )
    return ClinicalReviewTask(referral_id, trigger, now, now + REVIEW_CLOCK)


def dispose(
    task: ClinicalReviewTask,
    actor_role: str,
    reviewer_id: str,
    disposition: str,
    rationale: str,
    evidence_ref: str,
    now: datetime,
    qualified_reviewers: frozenset[str],
    evidence_source: str = "human",
) -> ClinicalReviewTask:
    if evidence_source == "model_score":
        raise DomainError(ProblemCode.ACTOR_NOT_ALLOWED, "a score cannot clear or create a clinical hold")
    if actor_role != R.CLINICAL_REVIEWER or reviewer_id not in qualified_reviewers:
        raise DomainError(
            ProblemCode.CLINICAL_HOLD_ACTIVE,
            "only a qualified clinical reviewer may dispose of a clinical hold",
        )
    if disposition not in ALLOWED_DISPOSITIONS:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "disposition not allowed")
    if not rationale.strip() or not evidence_ref.strip():
        raise DomainError(ProblemCode.MISSING_EVIDENCE, "rationale and evidence_ref are required")
    task.disposition, task.reviewer_id, task.rationale, task.evidence_ref = (
        disposition,
        reviewer_id,
        rationale,
        evidence_ref,
    )
    return task


# ---- representative authority --------------------------------------------------------------------
@dataclass(frozen=True)
class RepresentativeAuthority:
    status: str  # valid | revoked | disputed | expired
    permitted_scopes: frozenset[str]  # e.g. {"agree_to_service","receive_contact"}
    evidence_source: str
    verifier: str
    effective_from: datetime
    expires_at: datetime | None = None


def assert_can_act(authority: RepresentativeAuthority | None, scope: str, now: datetime) -> None:
    """Expired, revoked or disputed authority blocks service-agreement actions and PHI-bearing contact."""
    if authority is None:
        raise DomainError(ProblemCode.AUTHORITY_INVALID, "no representative authority on file")
    if authority.status != "valid":
        raise DomainError(ProblemCode.AUTHORITY_INVALID, f"representative authority is {authority.status}")
    if authority.expires_at is not None and authority.expires_at <= now:
        raise DomainError(ProblemCode.AUTHORITY_INVALID, "representative authority expired")
    if authority.effective_from > now:
        raise DomainError(ProblemCode.AUTHORITY_INVALID, "representative authority not yet effective")
    if scope not in authority.permitted_scopes:
        raise DomainError(ProblemCode.AUTHORITY_INVALID, f"scope '{scope}' not covered")


def population_scope() -> dict[str, None]:
    """H0.2 is open. Minors and proxies are neither included nor excluded by a recorded decision."""
    return {"minors": None, "proxies": None}


def assert_in_scope(*, is_minor: bool, acting_through_proxy: bool) -> None:
    """A minor, or someone acting through a proxy, is not in scope until H0.2 is decided."""
    if is_minor or acting_through_proxy:
        raise DomainError(
            ProblemCode.VALIDATION_ERROR,
            "minors and proxy scope are not decided (H0.2). This service does not decide them.",
        )


@dataclass(frozen=True)
class PatientFacts:
    """Four separate facts; none implies another."""

    preference_recorded: bool
    permission_to_contact: bool
    agreement_to_service: bool
    legal_authority_to_act: bool
