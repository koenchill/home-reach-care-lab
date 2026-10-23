"""The worklist is paged (OPS-10): the same order, an exact summary on every page, no skipped or repeated referral at a page boundary,
and a cost that does not grow with the length of the queue."""

from __future__ import annotations

import pytest
from sqlalchemy import event, select

from homereach import loadseed
from homereach.persistence import models as M

from .apihelp import NOW, TENANT, Env


def walk(env: Env, path: str = "/workspace", limit: int = 3, who: str = "coord", key: str = "queue") -> list[dict]:
    """Every row of a paged endpoint, following its cursor until it says there is no more."""
    rows, cursor = [], None
    for _ in range(500):
        sep = "&" if "?" in path else "?"
        r = env.call("GET", f"{path}{sep}limit={limit}" + (f"&cursor={cursor}" if cursor else ""), who)
        assert r.status_code == 200, r.text
        body = r.json()
        rows += body[key]
        cursor = body["page"]["next_cursor"] if "page" in body else body["next_cursor"]
        if cursor is None:
            return rows
    raise AssertionError("the cursor never ended")


@pytest.fixture()
def env() -> Env:
    e = Env()
    e.init()
    return e


def test_the_default_page_holds_a_short_queue_whole_and_says_so(env):
    body = env.call("GET", "/workspace").json()
    assert body["page"] == {"limit": 50, "returned": 10, "total_open": 10, "next_cursor": None}
    assert len(body["queue"]) == body["summary"]["denominator"] == 10


def test_pages_join_up_to_exactly_the_whole_queue_in_the_same_order(env):
    whole = env.call("GET", "/workspace?limit=100").json()["queue"]
    paged = walk(env, limit=3)
    assert [r["id"] for r in paged] == [r["id"] for r in whole]
    assert len({r["id"] for r in paged}) == len(paged) == 10
    keys = [(r["service_priority"], -r["waiting_days"]) for r in paged]
    assert keys == sorted(keys)


def test_the_summary_describes_the_whole_queue_on_every_page_never_the_page(env):
    first = env.call("GET", "/workspace?limit=2").json()
    last_cursor = first["page"]["next_cursor"]
    second = env.call("GET", f"/workspace?limit=2&cursor={last_cursor}").json()
    assert first["page"]["returned"] == second["page"]["returned"] == 2 and first["page"]["total_open"] == 10
    for page in (first, second):
        assert page["summary"]["denominator"] == 10
        assert sum(page["summary"]["counts_by_state"].values()) == 10
    assert first["summary"] == second["summary"]
    assert "S-107" in first["summary"]["stale_holds"]  # a hold past its limit is reported even when its row is on a later page


def test_ties_in_priority_and_age_do_not_skip_or_repeat_a_referral_at_a_page_boundary(env):
    with env.session() as s:
        for ref in s.execute(select(M.Referral)).scalars():
            ref.service_priority, ref.received_at = 2, NOW  # every referral ties on both keys: only the id separates them
        s.commit()
    for limit in (1, 2, 3, 7):
        ids = [r["id"] for r in walk(env, limit=limit)]
        assert ids == sorted(ids) and len(ids) == len(set(ids)) == 10


def test_closed_referrals_leave_the_queue_but_stay_in_the_counts(env):
    with env.session() as s:
        s.get(M.Referral, "S-101").state = "closed"
        s.commit()
    body = env.call("GET", "/workspace").json()
    assert "S-101" not in [r["id"] for r in body["queue"]]
    assert body["summary"]["denominator"] == 9 and body["summary"]["counts_by_state"]["closed"] == 1 and body["page"]["total_open"] == 9


def test_the_page_size_is_clamped_to_the_maximum_and_a_nonsense_size_is_refused():
    e = Env(workspace_page_max=4, workspace_page_size=2)
    e.init()
    assert e.call("GET", "/workspace").json()["page"]["limit"] == 2
    clamped = e.call("GET", "/workspace?limit=100").json()["page"]
    assert (clamped["limit"], clamped["returned"], clamped["total_open"]) == (4, 4, 10) and clamped["next_cursor"] is not None
    assert e.call("GET", "/workspace?limit=0").status_code == 422
    assert e.call("GET", "/workspace?limit=-1").status_code == 422
    assert e.call("GET", "/workspace?limit=lots").status_code == 422


def test_an_unknown_cursor_is_refused_and_so_is_another_tenants(env):
    assert env.call("GET", "/workspace?cursor=NOPE").status_code == 422
    with env.session() as s:  # a second tenant with a referral of its own
        s.add(M.Tenant(id="t2", name="Other"))
        s.flush()
        s.add(M.Referral(id="T2-ONLY", tenant_id="t2", source_ref="syn-t2", patient_ref="pt-x", service="skilled_visit", region="north",
                         state="ready", received_at=NOW, state_entered_at=NOW))
        s.commit()
    assert env.call("GET", "/workspace?cursor=T2-ONLY").status_code == 422  # it exists, but not for this tenant
    assert env.call("GET", "/referrals?cursor=T2-ONLY").status_code == 422


def test_a_cursor_for_a_referral_that_has_since_left_the_queue_still_works(env):
    first = env.call("GET", "/workspace?limit=3").json()
    cursor = first["page"]["next_cursor"]
    with env.session() as s:
        s.get(M.Referral, cursor).state = "closed"  # the last one shown closes between two page requests
        s.commit()
    rest = env.call("GET", f"/workspace?limit=100&cursor={cursor}")
    assert rest.status_code == 200 and cursor not in [r["id"] for r in rest.json()["queue"]]
    assert len(rest.json()["queue"]) == 7  # everything after the cursor: the three shown are not repeated


def test_the_referral_list_uses_the_same_order_and_the_same_cursor(env):
    via_list = [r["id"] for r in walk(env, "/referrals", limit=4, key="items")]
    via_workspace = [r["id"] for r in walk(env, limit=4)]
    assert via_list == via_workspace  # nothing closed, so the same ten in the same order
    assert [r["id"] for r in walk(env, "/referrals?state=ready", limit=2, key="items")] != []


def test_the_page_never_carries_a_score_and_keeps_its_why_blocked_explanation(env):
    body = env.call("GET", "/workspace?limit=10").json()
    assert "score" not in str(body).lower()
    blocked = {r["id"]: r.get("why_blocked") for r in body["queue"]}
    assert set(blocked["S-106"]["missing"]) == {"eligibility", "supporting_data"}


def test_the_work_done_for_a_page_does_not_grow_with_the_queue():
    """The old handler read every referral and explained every blocked one: its cost grew with the queue. A page is a fixed number of
    statements however many referrals wait behind it."""

    def statements(extra: int) -> int:
        e = Env()
        e.init()
        if extra:
            with e.session() as s:
                loadseed.seed_volume(s, TENANT, referrals=extra, clinicians=2, now=NOW)
                s.commit()
        seen: list[str] = []
        event.listen(e.app.state.engine, "before_cursor_execute", lambda conn, cur, stmt, *a: seen.append(stmt))
        assert e.call("GET", "/workspace?limit=5").status_code == 200
        return len(seen)

    # A fixed few statements for the summary and the page, plus at most two to explain each blocked row on it: a ceiling that depends on the
    # page size and not on the queue. (The old handler issued a pair of statements for every blocked referral in the queue.)
    ceiling = 6 + 2 * 5
    small, large = statements(0), statements(400)
    assert small <= ceiling and large <= ceiling, (small, large, ceiling)


def test_the_page_settings_are_checked_at_startup():
    for kwargs in ({"workspace_page_size": 0}, {"workspace_page_size": 300}, {"workspace_page_max": 1001, "workspace_page_size": 5}):
        with pytest.raises(RuntimeError, match="HOMEREACH_WORKSPACE_PAGE_SIZE"):
            Env(**kwargs).settings.validate_for_production()
    Env(workspace_page_size=5, workspace_page_max=5).settings.validate_for_production()
