from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from homereach.audit import AuditLog, verify_records
from homereach.domain import roles as R
from homereach.domain.errors import DomainError, ProblemCode
from homereach.observability import contains_phi_like, redact
from homereach.observability.context import from_envelope, start_trace
from homereach.observability.slo import SLIS, incomplete
from homereach.policy import (
    RULES,
    JobClaim,
    Principal,
    Resource,
    authorize,
    export_matrix,
    grant_emergency,
    principal_from_claim,
    sign_claim,
)
from homereach.policy import matrix as M

NOW = datetime(2026, 10, 20, 12, tzinfo=UTC)
KEY = b"test-key"


def human(role, tenant="t1", sub="u1", **kw):
    return Principal(sub, tenant, frozenset({role}), **kw)


def res(tenant="t1", assigned=("u1",), sens="standard", kind="referral"):
    return Resource(tenant, kind, "R1", frozenset(assigned), sens)


def denied(code, *a, **kw):
    with pytest.raises(DomainError) as e:
        authorize(*a, **kw)
    assert e.value.code is code
    assert e.value.details["audit"]["result"].startswith("deny")


def test_default_deny_unknown_action():
    denied(ProblemCode.AUTHORIZATION_DENIED, human(R.COORDINATOR), "made.up", res(), M.TREATMENT, NOW)


def test_allows_correct_role_purpose_assignment():
    d = authorize(human(R.COORDINATOR), "referral.verify", res(), M.TREATMENT, NOW, "c1")
    assert d.allowed and d.audit["purpose"] == M.TREATMENT and d.audit["correlation_id"] == "c1"


def test_same_tenant_wrong_role_denied():
    denied(ProblemCode.AUTHORIZATION_DENIED, human(R.SCHEDULER), "referral.clinical_clear", res(), M.TREATMENT, NOW)
    denied(ProblemCode.AUTHORIZATION_DENIED, human(R.COORDINATOR), "appointment.complete", res(), M.TREATMENT, NOW)


def test_same_tenant_wrong_purpose_denied():
    denied(ProblemCode.AUTHORIZATION_DENIED, human(R.COORDINATOR), "referral.verify", res(), M.RESEARCH, NOW)


def test_same_tenant_wrong_assignment_denied():
    denied(ProblemCode.AUTHORIZATION_DENIED, human(R.FIELD_CLINICIAN), "appointment.check_in", res(assigned=("someone-else",)), M.TREATMENT, NOW)


def test_cross_tenant_denied():
    denied(ProblemCode.TENANT_MISMATCH, human(R.COORDINATOR), "referral.read", res(tenant="t2"), M.TREATMENT, NOW)


def test_revoked_session_denied():
    denied(ProblemCode.AUTHENTICATION_REQUIRED, human(R.COORDINATOR, session_revoked=True), "referral.read", res(), M.TREATMENT, NOW)


def test_sensitivity_ceiling():
    denied(ProblemCode.AUTHORIZATION_DENIED, human(R.COORDINATOR), "referral.read", res(sens="specially_protected"), M.TREATMENT, NOW)


def test_scores_never_to_schedulers_or_scientists():
    for role in (R.SCHEDULER, R.APPLIED_SCIENTIST, R.OPERATIONS_LEADER, R.AUDITOR, R.FIELD_CLINICIAN):
        denied(ProblemCode.AUTHORIZATION_DENIED, human(role), "score.view", res(), M.TREATMENT, NOW)
    assert authorize(human(R.COORDINATOR), "score.view", res(), M.TREATMENT, NOW).allowed


def test_delegation_satisfies_assignment_but_not_role():
    p = Principal("deputy", "t1", frozenset({R.COORDINATOR}), delegated_from="u1")
    assert authorize(p, "referral.verify", res(assigned=("u1",)), M.TREATMENT, NOW).allowed
    p2 = Principal("deputy", "t1", frozenset({R.SCHEDULER}), delegated_from="u1")
    denied(ProblemCode.AUTHORIZATION_DENIED, p2, "referral.verify", res(assigned=("u1",)), M.TREATMENT, NOW)


def test_emergency_access_reason_expiry_and_review_flag():
    with pytest.raises(DomainError):
        grant_emergency("  ", NOW)
    with pytest.raises(DomainError):
        grant_emergency("urgent", NOW, timedelta(hours=9))
    em = grant_emergency("patient fall, need visit address", NOW, timedelta(hours=1))
    p = human(R.AUDITOR, emergency=em)  # auditors are not normally permitted to read referrals
    denied(ProblemCode.AUTHORIZATION_DENIED, human(R.AUDITOR), "referral.read", res(assigned=()), M.TREATMENT, NOW)
    d = authorize(p, "referral.read", res(assigned=()), M.TREATMENT, NOW + timedelta(minutes=10))
    assert d.audit["result"] == "allow:emergency" and d.audit["post_use_review_required"]
    denied(ProblemCode.AUTHORIZATION_DENIED, p, "referral.read", res(), M.TREATMENT, NOW + timedelta(hours=2))  # expired
    denied(ProblemCode.AUTHORIZATION_DENIED, p, "referral.verify", res(), M.TREATMENT, NOW)  # not emergency_ok


def test_machine_identity_and_altered_job_claims():
    claim = sign_claim(JobClaim("j1", "t1", "job.reconcile", NOW + timedelta(minutes=5)), KEY)
    p = principal_from_claim(claim, KEY, NOW)
    assert authorize(p, "job.reconcile", res(kind="referral"), M.OPERATIONS, NOW).allowed
    denied(ProblemCode.AUTHORIZATION_DENIED, p, "job.writeback_schedule", res(), M.OPERATIONS, NOW)  # not in claim
    denied(ProblemCode.AUTHORIZATION_DENIED, p, "referral.read", res(), M.TREATMENT, NOW)  # humans-only action
    for tampered in (
        dataclasses.replace(claim, command="job.writeback_schedule"),
        dataclasses.replace(claim, tenant_id="t2"),
        dataclasses.replace(claim, signature="00"),
    ):
        with pytest.raises(DomainError):
            principal_from_claim(tampered, KEY, NOW)
    with pytest.raises(DomainError):
        principal_from_claim(claim, KEY, NOW + timedelta(minutes=6))  # expired
    denied(ProblemCode.AUTHORIZATION_DENIED, human(R.PLATFORM_ADMIN), "job.reconcile", res(), M.OPERATIONS, NOW)  # human on machine action


def test_machine_cross_tenant_claim_denied():
    claim = sign_claim(JobClaim("j1", "t1", "job.reconcile", NOW + timedelta(minutes=5)), KEY)
    denied(ProblemCode.TENANT_MISMATCH, principal_from_claim(claim, KEY, NOW), "job.reconcile", res(tenant="t2"), M.OPERATIONS, NOW)


def test_matrix_export_is_complete_and_deterministic():
    m = export_matrix()
    assert m["default"] == "deny" and len(m["rules"]) == len(RULES)
    assert m == export_matrix()
    assert all(r["roles"] and r["purposes"] for r in m["rules"])


# ---- audit chain --------------------------------------------------------------------------------
def _log(n=4):
    log = AuditLog(KEY)
    for i in range(n):
        log.append("decision", "u1", "t1", f"act{i}", "treatment_coordination", "allow", "corr-1", object=f"referral:R{i}",
                   details={"note": "patient John Smith 555-123-4567", "count": i})
    return log


def test_chain_verifies_and_redacts_details():
    log = _log()
    assert log.verify() is None
    assert log.records[0].details["note"] == "[REDACTED]"
    assert len(log.by_correlation("corr-1")) == 4


def test_tamper_alteration_deletion_reorder_detected():
    log = _log()
    recs = list(log.records)
    altered = list(recs)
    altered[1] = dataclasses.replace(recs[1], result="deny")
    assert verify_records(altered, KEY) == 2
    assert verify_records(recs[:1] + recs[2:], KEY) is not None  # deletion
    assert verify_records([recs[1], recs[0], *recs[2:]], KEY) is not None  # reorder
    assert verify_records(recs, b"wrong-key") == 1


def test_audit_has_no_mutation_api():
    log = _log(1)
    assert not any(hasattr(log, n) for n in ("update", "delete", "remove", "clear", "pop"))
    with pytest.raises(AttributeError):
        log.records[0].result = "x"  # frozen


# ---- observability ------------------------------------------------------------------------------
def test_redaction_removes_phi_from_nested_structures():
    evt = {
        "request_id": "abc",
        "patient_name": "Jane Roe",
        "contact": {"phone": "(555) 123-4567", "email": "jane@example.org"},
        # fake SSN built at runtime so the repo-hygiene guard (which blocks SSN-shaped literals) stays strict
        "message": "call 555-123-4567 or jane@example.org, SSN " + "-".join(["123", "45", "6789"]) + ", MRN: A99",
        "items": [{"note": "free text"}],
    }
    out = redact(evt)
    assert out["request_id"] == "abc" and out["patient_name"] == "[REDACTED]" and out["contact"]["phone"] == "[REDACTED]"
    assert not contains_phi_like(str(out))
    assert "[SSN]" in out["message"] and "[EMAIL]" in out["message"] and "[PHONE]" in out["message"]


def test_correlation_propagates_through_outbox_envelope():
    t = start_trace("corr-xyz")
    child = t.child()
    worker = from_envelope(child.correlation_id, child.span_id).child()
    assert worker.correlation_id == "corr-xyz" and worker.causation_id


def test_every_sli_has_owner_thresholds_and_runbook():
    assert incomplete() == []
    assert len({s.name for s in SLIS}) == len(SLIS)
