"""Lists that grow over the years (legal holds, identity reviews, the disclosure log) come back one page at a time, in a fixed order, with an
explicit cursor, so a long list is never cut short without saying so and one request never reads the whole table."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event

from homereach.persistence import models as M

from .apihelp import Env

T0 = datetime(2026, 10, 1, 8, 0, tzinfo=UTC)


def when(i: int) -> datetime:
    return T0 + timedelta(minutes=i // 3)  # three rows share each timestamp, so the order has to fall back on the id


def add_holds(s, n: int, tenant: str = "t1", released_every: int = 0) -> None:
    for i in range(n):
        released = released_every and i % released_every == 0
        s.add(M.LegalHold(id=f"h-{tenant}-{i:04d}", tenant_id=tenant, scope_kind="tenant", scope_ref="*", matter_ref=f"M-{i}", placed_by="priv-1",
                          placed_at=when(i), released_at=when(i) + timedelta(days=1) if released else None,
                          released_by="priv-1" if released else None, release_ref="REL-1" if released else None))


def add_reviews(s, n: int, tenant: str = "t1") -> None:
    for i in range(n):
        s.add(M.IdentityReview(id=f"ir-{tenant}-{i:04d}", tenant_id=tenant, referral_id="S-101", candidate_patient_ref="p", identifier_token="i",
                               demographic_token="d", reason="possible_duplicate", created_at=when(i)))


def add_disclosures(s, n: int, tenant: str = "t1", patient: str = "pt-1") -> None:
    for i in range(n):
        s.add(M.AccessDisclosureLog(id=f"d-{tenant}-{patient}-{i:04d}", tenant_id=tenant, patient_ref=patient, disclosed_to="payer-x",
                                    purpose="payment", at=when(i), by=f"user-{i:04d}"))  # the response has no id: `by` tells rows apart


# name, path, who, add rows, id prefix that marks this list's rows
CASES = {
    "legal-holds": ("/legal-holds", "priv", add_holds),
    "identity-reviews": ("/identity-reviews", "coord", add_reviews),
    "disclosures": ("/patients/pt-1/disclosures", "priv", add_disclosures),
}


def make(name: str, n: int) -> tuple[Env, str, str]:
    path, who, add = CASES[name]
    env = Env()
    env.init()
    with env.session() as s:
        add(s, n)
        s.commit()
    return env, path, who


def walk(env: Env, path: str, who: str, limit: int | None = None) -> tuple[list[str], list[int]]:
    ids, sizes, cursor = [], [], None
    for _ in range(1000):
        q = [f"limit={limit}"] if limit else []
        if cursor:
            q.append(f"cursor={cursor}")
        r = env.call("GET", path + ("?" + "&".join(q) if q else ""), who)
        assert r.status_code == 200, r.text
        body = r.json()
        ids += [i["id"] if "id" in i else i["at"] + i["by"] for i in body["items"]]
        sizes.append(len(body["items"]))
        cursor = body["next_cursor"]
        if cursor is None:
            return ids, sizes
    raise AssertionError("the cursor never ended")


@pytest.mark.parametrize("name", CASES)
def test_pages_join_without_gaps_or_repeats_and_the_last_page_says_so(name):
    env, path, who = make(name, 11)
    ids, sizes = walk(env, path, who, limit=4)
    assert sizes == [4, 4, 3]
    assert len(ids) == len(set(ids)) == 11
    whole = env.call("GET", path + "?limit=500", who).json()
    assert whole["next_cursor"] is None
    assert ids == [i["id"] if "id" in i else i["at"] + i["by"] for i in whole["items"]], "the pages are the same list as one big page"


@pytest.mark.parametrize("name", CASES)
def test_a_page_that_ends_exactly_at_the_end_has_no_cursor(name):
    env, path, who = make(name, 8)
    assert walk(env, path, who, limit=4)[1] == [4, 4]
    assert env.call("GET", path + "?limit=8", who).json()["next_cursor"] is None


@pytest.mark.parametrize("name", CASES)
def test_the_default_page_is_bounded_and_the_maximum_is_enforced(name):
    env, path, who = make(name, 130)
    first = env.call("GET", path, who).json()
    assert len(first["items"]) == 100 and first["next_cursor"] is not None
    assert len(env.call("GET", path + "?limit=500", who).json()["items"]) == 130
    for bad in ("0", "-1", "501", "abc"):
        assert env.call("GET", path + f"?limit={bad}", who).status_code == 422, bad


@pytest.mark.parametrize("name", CASES)
def test_a_short_list_keeps_its_old_shape_and_adds_a_null_cursor(name):
    env, path, who = make(name, 2)
    body = env.call("GET", path, who).json()
    assert len(body["items"]) == 2 and body["next_cursor"] is None
    assert set(body) - {"patient_ref", "recorded", "not_recorded"} == {"items", "next_cursor"}


@pytest.mark.parametrize("name", CASES)
def test_an_unknown_cursor_and_another_tenants_cursor_are_refused(name):
    env, path, who = make(name, 6)
    path_, _, add = CASES[name]
    with env.session() as s:
        add(s, 4, tenant="t2")
        s.commit()
    assert env.call("GET", path + "?cursor=never-existed", who).status_code == 422
    other = {"legal-holds": "h-t2-0001", "identity-reviews": "ir-t2-0001", "disclosures": "d-t2-pt-1-0001"}[name]
    assert env.call("GET", path + f"?cursor={other}", who).status_code == 422, "a position in another tenant's list must not be usable"
    ids, _ = walk(env, path, who, limit=2)
    assert len(ids) == 6 and not any("t2" in i for i in ids)


def test_a_cursor_from_another_patients_log_is_refused():
    env, path, who = make("disclosures", 5)
    with env.session() as s:
        add_disclosures(s, 5, patient="pt-2")
        s.commit()
    assert env.call("GET", path + "?cursor=d-t1-pt-2-0001", who).status_code == 422
    assert len(walk(env, path, who, limit=2)[0]) == 5


def test_released_holds_are_paged_too_and_the_active_list_is_unchanged():
    env = Env()
    env.init()
    with env.session() as s:
        add_holds(s, 30, released_every=3)
        s.commit()
    assert len(walk(env, "/legal-holds", "priv", limit=4)[0]) == 20, "10 of the 30 were released, so 20 are active"
    ids, cursor = [], None
    for _ in range(50):
        r = env.call("GET", "/legal-holds?active_only=false&limit=7" + (f"&cursor={cursor}" if cursor else ""), "priv").json()
        ids += [h["id"] for h in r["items"]]
        cursor = r["next_cursor"]
        if cursor is None:
            break
    assert len(ids) == len(set(ids)) == 30


@pytest.mark.parametrize("name", CASES)
def test_the_first_page_costs_the_same_queries_for_a_short_list_as_for_a_long_one(name):
    def count(n: int) -> int:
        env, path, who = make(name, n)
        with env.session() as s:
            eng = s.get_bind()
        hits = [0]

        def hit(*a) -> None:
            hits[0] += 1

        env.call("GET", path, who)
        event.listen(eng, "before_cursor_execute", hit)
        try:
            assert env.call("GET", path, who).status_code == 200
        finally:
            event.remove(eng, "before_cursor_execute", hit)
        return hits[0]

    small, large = count(5), count(400)
    assert small == large, f"queries grew with the list: {small} for 5 rows, {large} for 400"
