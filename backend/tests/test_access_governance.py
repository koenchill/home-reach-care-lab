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


def test_the_two_access_offices_are_different_people_and_the_role_map_cannot_grant_system():
    from homereach.domain import roles as R

    officers = {R.PRIVACY_OFFICIAL, R.PRIVACY_OFFICIAL_BACKUP, R.SECURITY_OFFICIAL, R.SECURITY_OFFICIAL_BACKUP}
    assert len(officers) == 4
    assert R.PRIVACY_OFFICIAL != R.SECURITY_OFFICIAL
    mapping = R.standard_oidc_role_map()
    assert mapping[R.PRIVACY_OFFICER] == "privacy_officer" and mapping[R.TENANT_ADMIN] == "tenant_admin"
    assert "system" not in mapping and set(mapping) == R.HUMAN_ROLES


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


def test_access_matrix_is_the_rules_and_denies_by_default(env):
    assert env.call("GET", "/access/matrix", "coord").status_code == 403
    r = env.call("GET", "/access/matrix", "priv")
    assert r.status_code == 200
    body = r.json()
    assert body["default"] == "deny" and body["version"] == "1"
    actions = {rule["action"] for rule in body["rules"]}
    assert "referral.read" in actions and "audit.read" in actions
    assert all("secret" not in rule for rule in body["rules"])
    assert env.call("GET", "/access/matrix", "audit").status_code == 200
    assert env.call("GET", "/access/matrix", "tadmin").status_code == 200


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
    assert r.json()["state"] == "pending_countersignature"  # one signature is not a sign-off (dual control)
    seq = r.json()["audit_seq"]
    assert next(a for a in audit_rows(env) if a.seq == seq).action == "access.review.attest"
    pending = env.call("GET", "/access/review-report", "tadmin").json()["attestation"]
    assert pending["overdue"] is True and pending["last_attested_at"] is None and pending["pending"]["signed_by"] == "tadm-1"
    done = env.call("POST", f"/access/attestations/{r.json()['id']}/countersign", "priv",
                    json={"report_digest": report_digest(env, "priv"), "confirm_distinct_person": True})
    assert done.status_code == 200, done.text
    after = env.call("GET", "/access/review-report", "tadmin").json()["attestation"]
    assert after["last_attested_by"] == "tadm-1" and after["last_countersigned_by"] == "priv-1" and after["overdue"] is False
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


# ---- dual control: suspending someone and signing a review need a second person in the other role ----------------------------
def state_of(env: Env, subject: str, who: str = "tadmin") -> dict:
    return next(p for p in env.call("GET", "/access/review-report", who).json()["principals"] if p["subject"] == subject)


def confirm(env: Env, who: str, subject: str = "coord-1", **body):
    return env.call("POST", f"/access/subjects/{subject}/suspend/confirm", who, json={"confirm_distinct_person": True, **body})


def other_admin(sub: str, *roles: str) -> dict:
    return token_for(sub, list(roles))


def test_a_suspension_takes_effect_at_once_and_is_flagged_until_the_other_role_confirms(env):
    assert env.call("GET", "/referrals/S-101", "coord").status_code == 200
    r = env.call("POST", "/access/subjects/coord-1/suspend", "tadmin", json={"reason": "left the organisation"})
    assert r.status_code == 200 and r.json()["confirmation"] == "pending" and r.json()["confirm_by_role"] == "privacy_officer"
    assert env.call("GET", "/referrals/S-101", "coord").status_code == 401  # confirmation does not delay the denial
    p = state_of(env, "coord-1")
    assert p["suspension_confirmation"] == "pending" and p["suspension_confirmed_by"] is None and p["suspension_confirm_by"]
    totals = env.call("GET", "/access/review-report", "tadmin").json()["totals"]
    assert totals["suspensions_unconfirmed"] == 1 and totals["suspensions_unconfirmed_overdue"] == 0

    assert confirm(env, "tadmin").status_code == 403  # not the person who suspended
    assert confirm(env, "ops").status_code == 403  # not an access administrator
    same_role = env.client.post("/api/v1/access/subjects/coord-1/suspend/confirm", json={"confirm_distinct_person": True},
                                headers=other_admin("tadm-2", "tenant_admin"))
    assert same_role.status_code == 403 and "privacy_officer" in same_role.text  # a different person, but the same role
    assert env.call("POST", "/access/subjects/coord-1/suspend/confirm", "priv", json={}).status_code == 422  # the statement is required
    assert env.call("POST", "/access/subjects/coord-1/suspend/confirm", "priv", json={"confirm_distinct_person": False}).status_code == 422
    assert state_of(env, "coord-1")["suspension_confirmation"] == "pending"

    ok = confirm(env, "priv")
    assert ok.status_code == 200, ok.text
    assert ok.json()["confirmation"] == "confirmed" and ok.json()["confirmed_by"] == "priv-1"
    p = state_of(env, "coord-1")
    assert p["suspension_confirmation"] == "confirmed" and p["suspension_confirmed_by"] == "priv-1" and p["suspended"] is True
    assert env.call("GET", "/access/review-report", "tadmin").json()["totals"]["suspensions_unconfirmed"] == 0
    assert confirm(env, "priv").status_code == 409  # only once
    assert env.call("GET", "/referrals/S-101", "coord").status_code == 401
    rows = [a for a in audit_rows(env, kind="auth") if a.action == "access.subject.suspend.confirm" and a.result == "allow"]
    assert len(rows) == 1 and rows[0].actor == "priv-1"  # the refused attempts are in the chain as denials, not as confirmations
    assert rows[0].details == {"suspended_by": "tadm-1", "late": False, "distinct_person_attested": True}
    assert chain_intact(env)


def test_confirming_a_suspension_needs_a_suspended_subject_and_is_per_tenant(env):
    assert confirm(env, "priv").status_code == 409  # coord-1 is not suspended
    suspend_coord(env)
    other = {"authorization": f"Bearer {mint_token(KEY, 'priv-9', 't2', ['privacy_officer'])}"}
    r = env.client.post("/api/v1/access/subjects/coord-1/suspend/confirm", json={"confirm_distinct_person": True}, headers=other)
    assert r.status_code == 409  # t2 has no suspended coord-1: it cannot reach t1's row
    assert state_of(env, "coord-1")["suspension_confirmation"] == "pending"


def test_an_unconfirmed_suspension_becomes_overdue_blocks_the_sign_off_and_is_counted(env):
    suspend_coord(env)
    env.now += access.SUSPEND_CONFIRM_WITHIN + timedelta(hours=1)
    assert state_of(env, "coord-1", "priv")["suspension_confirmation"] == "overdue"
    assert env.call("GET", "/access/review-report", "priv").json()["totals"]["suspensions_unconfirmed_overdue"] == 1
    text = env.client.get("/metrics", headers={"authorization": "Bearer metrics-token-for-tests"}).text
    assert sample(text, "homereach_suspensions_unconfirmed_overdue") == 1
    assert sample(text, "homereach_sli_measured", sli="suspension_unconfirmed_overdue") == 1
    blocked = env.call("POST", "/access/attestations", "tadmin", json={"report_digest": report_digest(env)})
    assert blocked.status_code == 409 and "confirmed" in blocked.text

    assert confirm(env, "priv").status_code == 200  # late is allowed, and said to be late
    late = [a for a in audit_rows(env, action="access.subject.suspend.confirm", kind="auth") if a.result == "allow"]
    assert len(late) == 1 and late[0].details["late"] is True
    assert env.call("POST", "/access/attestations", "tadmin", json={"report_digest": report_digest(env)}).status_code == 201
    env.app.state.measurements.refresh(force=True)  # the scrape is cached for a short while
    text = env.client.get("/metrics", headers={"authorization": "Bearer metrics-token-for-tests"}).text
    assert sample(text, "homereach_suspensions_unconfirmed_overdue") == 0


def test_when_the_suspender_holds_both_roles_or_the_record_is_old_any_different_administrator_confirms(env):
    both = other_admin("both-1", "tenant_admin", "privacy_officer")
    assert env.client.post("/api/v1/access/subjects/coord-1/suspend", json={"reason": "left the organisation"}, headers=both).status_code == 200
    assert confirm(env, "tadmin").status_code == 200  # no other role exists to ask for; a different person is enough

    assert env.call("POST", "/access/subjects/clin-1/suspend", "tadmin", json={"reason": "left the organisation"}).status_code == 200
    with env.session() as s:
        s.get(M.AccessSubject, (TENANT, "clin-1")).suspended_by_roles = None  # suspended before the roles were kept
        s.commit()
    same_role = env.client.post("/api/v1/access/subjects/clin-1/suspend/confirm", json={"confirm_distinct_person": True},
                                headers=other_admin("tadm-2", "tenant_admin"))
    assert same_role.status_code == 200, same_role.text


def test_someone_holding_both_roles_can_confirm_because_they_hold_the_other_one(env):
    suspend_coord(env)  # by a tenant administrator
    both = other_admin("both-1", "tenant_admin", "privacy_officer")
    r = env.client.post("/api/v1/access/subjects/coord-1/suspend/confirm", json={"confirm_distinct_person": True}, headers=both)
    assert r.status_code == 200, r.text


def test_a_new_suspension_after_a_restoration_needs_its_own_confirmation(env):
    suspend_coord(env)
    assert confirm(env, "priv").status_code == 200
    env.call("POST", "/access/subjects/coord-1/restore", "tadmin")
    env.call("POST", "/access/subjects/coord-1/restore/approve", "priv")
    assert state_of(env, "coord-1")["suspension_confirmation"] is None
    assert env.call("POST", "/access/subjects/coord-1/suspend", "priv", json={"reason": "again"}).status_code == 200
    p = state_of(env, "coord-1")
    assert p["suspension_confirmation"] == "pending" and p["suspension_confirmed_by"] is None
    assert confirm(env, "tadmin").status_code == 200  # the privacy officer suspended, so the tenant administrator confirms


def first_signature(env: Env, who: str = "tadmin") -> dict:
    r = env.call("POST", "/access/attestations", who, json={"report_digest": report_digest(env, who), "comment": "quarterly review"})
    assert r.status_code == 201, r.text
    return r.json()


def countersign_as(env: Env, att: str, who: str, digest: str | None = None, **body):
    payload = {"report_digest": digest or report_digest(env, who), "confirm_distinct_person": True, **body}
    return env.call("POST", f"/access/attestations/{att}/countersign", who, json=payload)


def test_a_sign_off_counts_only_once_someone_in_the_other_role_countersigns(env):
    env.call("GET", "/access/review-report", "priv")  # both are in the register before anyone signs, so the reports match
    a = first_signature(env)
    assert a["state"] == "pending_countersignature" and a["needs_role"] == "privacy_officer" and a["valid_until"]
    att = env.call("GET", "/access/review-report", "tadmin").json()["attestation"]
    assert att["overdue"] is True and att["last_attested_at"] is None and att["pending"]["id"] == a["id"]

    assert countersign_as(env, a["id"], "tadmin").status_code == 403  # not the first signer
    other = env.client.post(f"/api/v1/access/attestations/{a['id']}/countersign", headers=other_admin("tadm-2", "tenant_admin"),
                            json={"report_digest": report_digest(env), "confirm_distinct_person": True})
    assert other.status_code == 403 and "privacy_officer" in other.text  # a different person in the same role
    assert countersign_as(env, a["id"], "ops", "0" * 64).status_code == 403
    assert env.call("POST", f"/access/attestations/{a['id']}/countersign", "priv",
                    json={"report_digest": report_digest(env, "priv")}).status_code == 422  # the statement is required
    assert countersign_as(env, a["id"], "priv", "0" * 64).status_code == 409  # not what they read
    assert env.call("GET", "/access/review-report", "tadmin").json()["attestation"]["last_attested_at"] is None

    done = countersign_as(env, a["id"], "priv", comment="read it")
    assert done.status_code == 200, done.text
    v = done.json()
    assert v["state"] == "countersigned" and v["countersigned_by"] == "priv-1"
    assert v["same_report"] is False  # the refused attempts above (ops-1, tadm-2) were seen and joined the register meanwhile
    att = env.call("GET", "/access/review-report", "tadmin").json()["attestation"]
    assert att["overdue"] is False and att["pending"] is None and att["last_attested_by"] == "tadm-1"
    assert att["last_countersigned_by"] == "priv-1" and att["last_attested_at"] == v["countersigned_at"]
    assert countersign_as(env, a["id"], "priv").status_code == 409  # only once
    rows = audit_rows(env, kind="auth")
    first = next(r for r in rows if r.action == "access.review.attest")
    second = next(r for r in rows if r.action == "access.review.countersign")
    assert first.details["stage"] == "first_signature" and first.seq < second.seq == v["countersign_audit_seq"]
    assert second.actor == "priv-1" and second.details["distinct_person_attested"] is True and second.details["same_report"] is False
    assert "read it" not in str([r.details for r in audit_rows(env)])  # free text stays out of the chain
    assert chain_intact(env)


def test_two_signers_who_read_the_same_report_are_recorded_as_having_done_so(env):
    env.call("GET", "/access/review-report", "priv")  # both in the register, and nothing changes between the two signatures
    a = first_signature(env)
    done = countersign_as(env, a["id"], "priv")
    assert done.status_code == 200 and done.json()["same_report"] is True
    assert done.json()["countersigned_digest"] == done.json()["report_digest"]


def test_two_signers_may_have_read_different_reports_and_the_record_says_so(env):
    a = first_signature(env)  # priv-1 has never been seen: reading the report as the privacy officer adds a row to the register
    done = countersign_as(env, a["id"], "priv")
    assert done.status_code == 200, done.text
    assert done.json()["same_report"] is False and done.json()["countersigned_digest"] != done.json()["report_digest"]
    assert next(r for r in audit_rows(env) if r.action == "access.review.countersign").details["same_report"] is False


def test_a_sign_off_waiting_for_its_second_signature_expires_and_can_be_replaced(env):
    a = first_signature(env)
    assert env.call("POST", "/access/attestations", "priv", json={"report_digest": report_digest(env, "priv")}).status_code == 409  # one at a time
    env.now += access.COUNTERSIGN_VALID + timedelta(minutes=1)
    late = countersign_as(env, a["id"], "priv")
    assert late.status_code == 409 and "in time" in late.text
    att = env.call("GET", "/access/review-report", "tadmin").json()["attestation"]
    assert att["pending"] is None and att["overdue"] is True and att["recent"][0]["state"] == "expired"
    assert env.call("POST", "/access/attestations", "priv", json={"report_digest": report_digest(env, "priv")}).status_code == 201


def test_a_waiting_sign_off_can_be_withdrawn_by_either_administrator_and_then_nothing_is_signed(env):
    a = first_signature(env)
    withdrawn = env.call("POST", f"/access/attestations/{a['id']}/withdraw", "priv")
    assert withdrawn.status_code == 200 and withdrawn.json()["state"] == "withdrawn" and withdrawn.json()["withdrawn_by"] == "priv-1"
    assert countersign_as(env, a["id"], "priv").status_code == 409
    assert env.call("POST", f"/access/attestations/{a['id']}/withdraw", "tadmin").status_code == 409  # not waiting any more
    att = env.call("GET", "/access/review-report", "tadmin").json()["attestation"]
    assert att["overdue"] is True and att["last_attested_at"] is None and att["pending"] is None
    assert env.call("POST", "/access/attestations", "tadmin", json={"report_digest": report_digest(env)}).status_code == 201  # a fresh start
    assert env.call("POST", f"/access/attestations/{a['id']}/withdraw", "ops").status_code == 403
    assert [r.action for r in audit_rows(env, kind="auth") if r.action.startswith("access.review.")][:2] == [
        "access.review.attest", "access.review.attest.withdraw"]


def test_countersigning_is_refused_while_a_break_glass_review_or_a_confirmation_became_overdue(env):
    a = first_signature(env)
    g = take(env).json()["id"]
    env.call("POST", f"{BG}/{g}/end", "ops")
    env.now += access.REVIEW_WITHIN + timedelta(hours=1)  # the review of that grant is now overdue; the sign-off itself is still valid
    blocked = countersign_as(env, a["id"], "priv")
    assert blocked.status_code == 409 and "overdue" in blocked.text
    assert env.call("POST", f"{BG}/{g}/review", "priv", json={"outcome": "appropriate"}).status_code == 200
    suspend_coord(env)
    env.now += access.SUSPEND_CONFIRM_WITHIN + timedelta(hours=1)
    assert countersign_as(env, a["id"], "priv").status_code == 409  # now a suspension is unconfirmed


def test_when_the_first_signer_holds_both_roles_any_different_administrator_may_countersign(env):
    both = other_admin("both-1", "tenant_admin", "privacy_officer")
    digest = env.client.get("/api/v1/access/review-report", headers=both).json()["digest"]
    r = env.client.post("/api/v1/access/attestations", json={"report_digest": digest}, headers=both)
    assert r.status_code == 201 and r.json()["needs_role"] == "privacy_officer or tenant_admin"
    assert countersign_as(env, r.json()["id"], "tadmin").status_code == 200


def test_a_sign_off_from_before_dual_control_still_counts_as_it_did(env):
    env.call("GET", "/access/review-report", "tadmin")
    with env.session() as s:
        s.add(M.AccessAttestation(id="att-000000000001", tenant_id=TENANT, attested_by="old-1", attested_at=env.now - timedelta(days=5),
                                  report_digest="a" * 64, counts={}, note=""))  # countersign_required defaults to false
        s.commit()
    att = env.call("GET", "/access/review-report", "tadmin").json()["attestation"]
    assert att["overdue"] is False and att["last_attested_by"] == "old-1" and att["last_countersigned_by"] is None
    assert att["recent"][0]["state"] == "signed" and att["pending"] is None


def test_countersigning_rules_for_ids_roles_and_tenants(env):
    a = first_signature(env)
    assert env.call("POST", "/access/attestations/att-ffffffffffff/countersign", "priv",
                    json={"report_digest": "0" * 64, "confirm_distinct_person": True}).status_code == 404
    assert env.call("POST", "/access/attestations/not-an-id/countersign", "priv",
                    json={"report_digest": "0" * 64, "confirm_distinct_person": True}).status_code == 422
    other = {"authorization": f"Bearer {mint_token(KEY, 'priv-9', 't2', ['privacy_officer'])}"}
    r = env.client.post(f"/api/v1/access/attestations/{a['id']}/countersign", headers=other,
                        json={"report_digest": "0" * 64, "confirm_distinct_person": True})
    assert r.status_code == 404  # another tenant's sign-off is not visible
    assert env.client.post(f"/api/v1/access/attestations/{a['id']}/withdraw", headers=other).status_code == 404
