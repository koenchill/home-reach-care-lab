"""ID-4: break-glass, the subject register, suspend/restore, the access review report and its attestation."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from homereach.api.auth import mint_token
from homereach.persistence import access
from homereach.persistence import models as M

from .apihelp import KEY, TENANT, Env
from .test_metrics import sample

REASON = "Patient is unreachable and the on-call supervisor needs the referral to coordinate."
BG = "/access/break-glass"


@pytest.fixture
def env() -> Env:
    e = Env(metrics_token="metrics-token-for-tests")
    e.init()
    return e


def take(env: Env, who: str = "ops", minutes: int = 30, reason: str = REASON):
    return env.call("POST", BG, who, json={"reason": reason, "minutes": minutes})


def audit_rows(env: Env, **where) -> list[M.AuditEventRow]:
    with env.session() as s:
        q = select(M.AuditEventRow).order_by(M.AuditEventRow.seq)
        for k, v in where.items():
            q = q.where(getattr(M.AuditEventRow, k) == v)
        return list(s.execute(q).scalars())


def chain_intact(env: Env) -> bool:
    with env.session() as s:
        return env.app.state.audit_sink.verify(s) is None


def token_for(sub: str, roles: list[str], tenant: str = TENANT) -> dict:
    return {"authorization": f"Bearer {mint_token(KEY, sub, tenant, roles)}"}


# ---- break-glass -------------------------------------------------------------------------------------------------------------
def test_break_glass_unlocks_only_emergency_actions_and_only_for_a_while(env):
    assert env.call("GET", "/referrals/S-101", "ops").status_code == 403  # an operations leader cannot read a referral
    r = take(env)
    assert r.status_code == 201, r.text
    grant = r.json()
    assert grant["state"] == "active" and grant["subject"] == "ops-1" and grant["review"]["status"] == "open"

    assert env.call("GET", "/referrals/S-101", "ops").status_code == 200  # the emergency-eligible action now works
    assert env.call("GET", "/referrals/S-101/slots", "ops").status_code == 403  # nothing else does

    uses = [r for r in audit_rows(env, actor="ops-1", kind="emergency_access") if r.action == "referral.read"]
    assert len(uses) == 1 and uses[0].result == "allow:emergency"
    assert uses[0].details["grant_id"] == grant["id"] and uses[0].details["post_use_review_required"] is True
    assert REASON not in str([r.details for r in audit_rows(env)])  # free text never enters the chain
    with env.session() as s:
        assert s.get(M.AccessGrant, grant["id"]).use_count == 1

    env.now += timedelta(minutes=31)
    assert env.call("GET", "/referrals/S-101", "ops").status_code == 403  # expired
    assert chain_intact(env)


def test_break_glass_is_refused_without_a_real_reason_or_for_the_wrong_roles(env):
    assert take(env, reason="because").status_code == 422
    assert take(env, minutes=4).status_code == 422
    assert take(env, minutes=241).status_code == 422
    for who in ("priv", "audit", "admin", "tadmin", "sci", "recon"):
        assert take(env, who).status_code == 403, who
    assert audit_rows(env, action="access.break_glass.grant") == []


def test_one_active_grant_at_a_time_and_three_a_day(env):
    first = take(env)
    assert first.status_code == 201
    assert take(env).status_code == 409  # already holding one
    assert env.call("POST", f"{BG}/{first.json()['id']}/end", "ops").status_code == 200
    for _ in range(2):
        g = take(env)
        assert g.status_code == 201
        assert env.call("POST", f"{BG}/{g.json()['id']}/end", "ops").status_code == 200
    assert take(env).status_code == 403  # a fourth in a day
    env.now += timedelta(days=1, minutes=1)
    assert take(env).status_code == 201


def test_a_holder_ends_their_own_grant_and_an_administrator_ends_anyones(env):
    g = take(env).json()["id"]
    assert env.call("POST", f"{BG}/{g}/end", "coord").status_code == 404  # someone else's: not visible to an ordinary user
    assert env.call("POST", f"{BG}/{g}/end", "tadmin").status_code == 200
    assert env.call("POST", f"{BG}/{g}/end", "tadmin").status_code == 409  # already over
    assert env.call("GET", "/referrals/S-101", "ops").status_code == 403


def test_grants_are_per_tenant(env):
    g = take(env).json()["id"]
    other = {"authorization": f"Bearer {mint_token(KEY, 'tadm-9', 't2', ['tenant_admin'])}"}
    r = env.client.post(f"/api/v1{BG}/{g}/end", headers=other)
    assert r.status_code == 404


# ---- review -------------------------------------------------------------------------------------------------------------------------
def test_review_is_by_someone_else_and_only_after_the_grant_is_over(env):
    h = token_for("opspriv-1", ["operations_leader", "privacy_officer"])
    g = env.client.post(f"/api/v1{BG}", json={"reason": REASON, "minutes": 30}, headers=h).json()["id"]
    review = f"/api/v1{BG}/{g}/review"
    assert env.call("POST", f"{BG}/{g}/review", "priv", json={"outcome": "appropriate"}).status_code == 409  # still active
    assert env.client.post(f"/api/v1{BG}/{g}/end", headers=h).status_code == 200
    assert env.client.post(review, json={"outcome": "appropriate"}, headers=h).status_code == 403  # not their own
    assert env.call("POST", f"{BG}/{g}/review", "coord", json={"outcome": "appropriate"}).status_code == 403
    assert env.call("POST", f"{BG}/{g}/review", "priv", json={"outcome": "inappropriate"}).status_code in (400, 422)  # needs a comment
    ok = env.call("POST", f"{BG}/{g}/review", "priv", json={"outcome": "inappropriate", "comment": "No emergency was in progress."})
    assert ok.status_code == 200, ok.text
    assert ok.json()["review"]["status"] == "reviewed" and ok.json()["review"]["outcome"] == "inappropriate"
    assert env.call("POST", f"{BG}/{g}/review", "tadmin", json={"outcome": "appropriate"}).status_code == 409  # only once
    assert [r.action for r in audit_rows(env, kind="emergency_access")] == [
        "access.break_glass.grant", "access.break_glass.end", "access.break_glass.review"]
    assert chain_intact(env)


# ---- the review report -------------------------------------------------------------------------------------------------------------
def test_break_glass_appears_in_the_audit_chain_and_in_the_review_report(env):
    g = take(env).json()
    assert env.call("GET", "/referrals/S-101", "ops").status_code == 200
    assert env.call("GET", "/referrals/S-102", "ops").status_code == 200
    env.call("POST", f"{BG}/{g['id']}/end", "ops")

    report = env.call("GET", "/access/review-report", "priv")
    assert report.status_code == 200, report.text
    body = report.json()
    entry = next(x for x in body["break_glass"] if x["id"] == g["id"])
    assert entry["subject"] == "ops-1" and entry["reason"] == REASON and entry["use_count"] == 2
    assert entry["review"]["status"] == "pending" and entry["state"] == "ended"
    assert [u["action"] for u in entry["uses"]] == ["referral.read", "referral.read"]

    by_seq = {r.seq: r for r in audit_rows(env)}  # every figure in the report points at a record in the chain
    assert by_seq[entry["granted_audit_seq"]].action == "access.break_glass.grant"
    for use in entry["uses"]:
        assert by_seq[use["audit_seq"]].kind == "emergency_access" and by_seq[use["audit_seq"]].details["grant_id"] == g["id"]
    assert body["totals"]["break_glass_grants"] == 1 and body["totals"]["break_glass_uses"] == 2
    assert chain_intact(env)

    assert env.call("GET", "/access/review-report", "audit").status_code == 200
    assert env.call("GET", "/access/review-report", "tadmin").status_code == 200
    assert env.call("GET", "/access/review-report", "coord").status_code == 403
    assert env.call("GET", "/access/review-report", "ops").status_code == 403


def test_the_register_records_who_was_seen_and_audits_new_and_changed_roles(env):
    env.call("GET", "/referrals/S-101", "coord")
    env.call("GET", "/referrals/S-101", "coord")
    env.call("GET", "/access/review-report", "tadmin")
    first = [r for r in audit_rows(env, action="access.subject_first_seen") if r.object == "subject:coord-1"]
    assert len(first) == 1 and first[0].details["roles"] == ["coordinator"] and first[0].details["privileged"] == []
    admin = next(r for r in audit_rows(env, action="access.subject_first_seen") if r.object == "subject:tadm-1")
    assert admin.details["privileged"] == ["tenant_admin"]  # a new privileged holder is visible when first seen

    promoted = token_for("coord-1", ["coordinator", "privacy_officer"])
    assert env.client.get("/api/v1/referrals/S-101", headers=promoted).status_code == 200
    changed = [r for r in audit_rows(env, action="access.roles_changed") if r.object == "subject:coord-1"]
    assert len(changed) == 1 and changed[0].details["added"] == ["privacy_officer"] == changed[0].details["privileged_added"]

    with env.session() as s:
        row = s.get(M.AccessSubject, (TENANT, "coord-1"))
        seen = row.last_seen_at
    env.now += access.OBSERVE_EVERY - timedelta(minutes=1)
    env.client.get("/api/v1/referrals/S-101", headers=promoted)
    with env.session() as s:
        assert s.get(M.AccessSubject, (TENANT, "coord-1")).last_seen_at == seen  # not rewritten on every request
    env.now += timedelta(minutes=2)
    env.client.get("/api/v1/referrals/S-101", headers=promoted)
    with env.session() as s:
        assert s.get(M.AccessSubject, (TENANT, "coord-1")).last_seen_at > seen


def test_the_report_flags_privileged_dormant_and_suspended_subjects(env):
    env.call("GET", "/referrals/S-101", "coord")
    env.call("GET", "/referrals/S-101", "clin1")
    env.now += timedelta(days=100)
    env.call("GET", "/access/review-report", "tadmin")  # tadm-1 is seen now; the others are not
    env.call("POST", "/access/subjects/clin-1/suspend", "tadmin", json={"reason": "left the organisation"})
    people = {p["subject"]: p for p in env.call("GET", "/access/review-report", "tadmin").json()["principals"]}
    assert people["coord-1"]["dormant"] is True and people["coord-1"]["privileged"] is False
    assert people["tadm-1"]["privileged"] is True and people["tadm-1"]["dormant"] is False
    assert people["clin-1"]["suspended"] is True and people["clin-1"]["dormant"] is False  # suspended is its own state


# ---- suspend and restore -----------------------------------------------------------------------------------------------------------
def test_suspending_a_subject_denies_them_at_once_and_restoring_lets_them_back(env):
    assert env.call("GET", "/referrals/S-101", "coord").status_code == 200
    r = env.call("POST", "/access/subjects/coord-1/suspend", "tadmin", json={"reason": "left the organisation"})
    assert r.status_code == 200 and r.json()["suspended"] is True
    denied = env.call("GET", "/referrals/S-101", "coord")
    assert denied.status_code == 401
    assert any(a.result == "deny:session revoked" and a.actor == "coord-1" for a in audit_rows(env, kind="auth"))
    assert env.call("POST", "/access/subjects/coord-1/suspend", "tadmin", json={"reason": "again"}).status_code == 409
    asked = env.call("POST", "/access/subjects/coord-1/restore", "tadmin")
    assert asked.status_code == 200 and asked.json()["suspended"] is True and asked.json()["restore_state"] == "pending_approval"
    assert env.call("GET", "/referrals/S-101", "coord").status_code == 401  # asking is not enough
    assert env.call("POST", "/access/subjects/coord-1/restore/approve", "priv").status_code == 200
    assert env.call("GET", "/referrals/S-101", "coord").status_code == 200
    assert env.call("POST", "/access/subjects/coord-1/restore", "tadmin").status_code == 409  # no longer suspended
    changes = [a.action for a in audit_rows(env, kind="auth") if a.action.startswith("access.subject.")]
    assert changes == ["access.subject.suspend", "access.subject.restore.request", "access.subject.restore"]  # beside the decision rows
    assert chain_intact(env)


def suspend_coord(env):
    assert env.call("POST", "/access/subjects/coord-1/suspend", "tadmin", json={"reason": "left the organisation"}).status_code == 200


def test_restoring_needs_a_different_administrator_to_approve(env):
    suspend_coord(env)
    assert env.call("POST", "/access/subjects/coord-1/restore/approve", "priv").status_code == 409  # nobody asked yet
    assert env.call("POST", "/access/subjects/coord-1/restore", "tadmin").status_code == 200
    assert env.call("POST", "/access/subjects/coord-1/restore", "priv").status_code == 409  # one request at a time
    assert env.call("POST", "/access/subjects/coord-1/restore/approve", "tadmin").status_code == 403  # not the one who asked
    assert env.call("POST", "/access/subjects/coord-1/restore/approve", "ops").status_code == 403  # not an administrator
    assert env.call("GET", "/referrals/S-101", "coord").status_code == 401
    people = {p["subject"]: p for p in env.call("GET", "/access/review-report", "tadmin").json()["principals"]}
    assert people["coord-1"]["suspended"] is True and people["coord-1"]["restore_requested_by"] == "tadm-1"
    assert env.call("POST", "/access/subjects/coord-1/restore/approve", "priv").status_code == 200
    people = {p["subject"]: p for p in env.call("GET", "/access/review-report", "tadmin").json()["principals"]}
    assert people["coord-1"]["suspended"] is False and people["coord-1"]["restore_requested_by"] is None
    approved = [a for a in audit_rows(env, kind="auth") if a.action == "access.subject.restore"]
    assert len(approved) == 1 and approved[0].actor == "priv-1"
    assert chain_intact(env)


def test_a_waiting_restoration_can_be_withdrawn_by_either_administrator_and_leaves_the_subject_suspended(env):
    suspend_coord(env)
    assert env.call("POST", "/access/subjects/coord-1/restore/cancel", "tadmin").status_code == 409  # nothing waiting
    env.call("POST", "/access/subjects/coord-1/restore", "tadmin")
    declined = env.call("POST", "/access/subjects/coord-1/restore/cancel", "priv")
    assert declined.status_code == 200 and declined.json()["restore_state"] == "none"
    assert env.call("POST", "/access/subjects/coord-1/restore/approve", "priv").status_code == 409  # the request is gone
    assert env.call("GET", "/referrals/S-101", "coord").status_code == 401
    assert env.call("POST", "/access/subjects/coord-1/restore", "priv").status_code == 200  # a fresh request is allowed
    assert [a.action for a in audit_rows(env, kind="auth") if a.action.startswith("access.subject.restore")] == [
        "access.subject.restore.request", "access.subject.restore.cancel", "access.subject.restore.request"]


def test_a_restoration_request_expires_and_cannot_be_approved_late(env):
    suspend_coord(env)
    env.call("POST", "/access/subjects/coord-1/restore", "tadmin")
    with env.session() as s:
        row = s.get(M.AccessSubject, (TENANT, "coord-1"))
        row.restore_requested_at = row.restore_requested_at - access.RESTORE_REQUEST_VALID - timedelta(minutes=1)
        s.commit()
    assert env.call("POST", "/access/subjects/coord-1/restore/approve", "priv").status_code == 409
    people = {p["subject"]: p for p in env.call("GET", "/access/review-report", "tadmin").json()["principals"]}
    assert people["coord-1"]["restore_requested_by"] is None  # an expired request is not shown as waiting
    assert env.call("POST", "/access/subjects/coord-1/restore", "priv").status_code == 200  # a new one replaces it
    assert env.call("POST", "/access/subjects/coord-1/restore/approve", "tadmin").status_code == 200


def test_suspension_rules(env):
    assert env.call("POST", "/access/subjects/tadm-1/suspend", "tadmin", json={"reason": "oops"}).status_code == 403  # not oneself
    assert env.call("POST", "/access/subjects/coord-1/suspend", "coord", json={"reason": "not allowed"}).status_code == 403
    assert env.call("POST", "/access/subjects/bad subject/suspend", "tadmin", json={"reason": "not allowed"}).status_code == 422
    assert env.call("POST", "/access/subjects/never-seen-1/suspend", "tadmin", json={"reason": "offboarding"}).status_code == 200
    gone = env.client.get("/api/v1/referrals/S-101", headers=token_for("never-seen-1", ["coordinator"]))
    assert gone.status_code == 401  # denied from its very first request
    other = {"authorization": f"Bearer {mint_token(KEY, 'tadm-9', 't2', ['tenant_admin'])}"}
    assert env.client.post("/api/v1/access/subjects/coord-1/suspend", json={"reason": "x-tenant"}, headers=other).status_code == 200
    assert env.call("GET", "/referrals/S-101", "coord").status_code == 200  # t2's row is t2's own; t1's coord-1 is untouched


def test_suspending_a_subject_ends_their_break_glass(env):
    g = take(env).json()["id"]
    assert env.call("GET", "/referrals/S-101", "ops").status_code == 200
    assert env.call("POST", "/access/subjects/ops-1/suspend", "tadmin", json={"reason": "misuse suspected"}).status_code == 200
    with env.session() as s:
        row = s.get(M.AccessGrant, g)
        assert row.ended_by == "tadm-1"
    assert env.call("GET", "/referrals/S-101", "ops").status_code == 401


# ---- attestation --------------------------------------------------------------------------------------------------------------------
def report_digest(env: Env, who: str = "tadmin") -> str:
    return env.call("GET", "/access/review-report", who).json()["digest"]


def test_attestation_is_of_a_specific_report_and_is_audited(env):
    body = env.call("GET", "/access/review-report", "tadmin").json()
    assert body["attestation"]["overdue"] is True and body["attestation"]["last_attested_at"] is None
    r = env.call("POST", "/access/attestations", "tadmin", json={"report_digest": report_digest(env), "comment": "quarterly review"})
    assert r.status_code == 201, r.text
    seq = r.json()["audit_seq"]
    assert next(a for a in audit_rows(env) if a.seq == seq).action == "access.review.attest"
    after = env.call("GET", "/access/review-report", "tadmin").json()["attestation"]
    assert after["last_attested_by"] == "tadm-1" and after["overdue"] is False
    assert env.call("POST", "/access/attestations", "tadmin", json={"report_digest": "0" * 64}).status_code == 409  # not what was read
    assert env.call("POST", "/access/attestations", "coord", json={"report_digest": "0" * 64}).status_code == 403
    env.now += access.ATTEST_EVERY + timedelta(days=1)
    assert env.call("GET", "/access/review-report", "tadmin").json()["attestation"]["overdue"] is True


def test_an_overdue_break_glass_review_blocks_the_sign_off_until_it_is_done(env):
    g = take(env).json()["id"]
    env.call("POST", f"{BG}/{g}/end", "ops")
    env.now += access.REVIEW_WITHIN + timedelta(hours=1)
    assert env.call("GET", "/access/review-report", "priv").json()["break_glass"][0]["review"]["status"] == "overdue"
    blocked = env.call("POST", "/access/attestations", "tadmin", json={"report_digest": report_digest(env)})
    assert blocked.status_code == 409 and "overdue" in blocked.text
    assert env.call("POST", f"{BG}/{g}/review", "priv", json={"outcome": "appropriate"}).status_code == 200
    assert env.call("POST", "/access/attestations", "tadmin", json={"report_digest": report_digest(env)}).status_code == 201


# ---- operations visibility ------------------------------------------------------------------------------------------------------------
def test_break_glass_is_visible_to_metrics_and_an_overdue_review_is_counted(env):
    g = take(env).json()["id"]
    env.call("GET", "/referrals/S-101", "ops")
    env.call("POST", f"{BG}/{g}/end", "ops")
    env.now += access.REVIEW_WITHIN + timedelta(hours=1)
    text = env.client.get("/metrics", headers={"authorization": "Bearer metrics-token-for-tests"}).text
    assert sample(text, "homereach_break_glass_grants_total") == 1 and sample(text, "homereach_break_glass_uses_total") == 1
    assert sample(text, "homereach_break_glass_reviews_overdue") == 1
    assert sample(text, "homereach_sli_measured", sli="break_glass_review_overdue") == 1
