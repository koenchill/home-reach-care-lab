"""Reading what the scheduler needs (clinicians with their busy times, resource pools) costs a fixed number of queries however many
clinicians and appointments there are, and gives the same answer as the one-query-per-clinician code it replaced."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from homereach import loadseed
from homereach.domain import scheduling as S
from homereach.persistence import models as M
from homereach.persistence import services as SV
from homereach.persistence.models import ACTIVE_APPT_STATES, Appointment, Clinician, Referral, ResourcePool

from .apihelp import NOW, Env

DAY0 = datetime(2026, 10, 26, 13, 0, tzinfo=UTC)
STATES = (*ACTIVE_APPT_STATES, "completed", "cancelled_patient", "cancelled_operational")


# ---- the code that was replaced, kept as the reference ----------------------------------------------------------------------------
def legacy_clinicians(session: Session, tenant_id: str, exclude_appointment: str | None = None) -> list[S.Clinician]:
    out = []
    for c in session.execute(select(Clinician).where(Clinician.tenant_id == tenant_id)).scalars():
        busy_rows = session.execute(select(Appointment).where(
            Appointment.tenant_id == tenant_id, Appointment.clinician_id == c.id, Appointment.state.in_(ACTIVE_APPT_STATES))).scalars().all()
        busy = []
        for a in busy_rows:
            if a.id == exclude_appointment:
                continue
            ref = session.get(Referral, a.referral_id)
            busy.append(S.Busy(S.Interval(a.start, a.end), ref.patient_location if ref else "unknown"))
        out.append(S.Clinician(
            id=c.id, credential=S.Credential(c.license_state, c.license_ref, c.license_expires, c.license_verified, frozenset(c.scope)),
            languages=frozenset(c.languages), service_areas=frozenset(c.service_areas),
            shifts=[SV._interval(a, b) for a, b in c.shifts], busy=busy, home_base=c.home_base))
    return out


def legacy_pools(session: Session, tenant_id: str):
    interp, equip = None, {}
    for p in session.execute(select(ResourcePool).where(ResourcePool.tenant_id == tenant_id)).scalars():
        pool = S.ResourcePool(p.id, p.capacity)
        active = session.execute(select(Appointment).where(
            Appointment.tenant_id == tenant_id, Appointment.state.in_(ACTIVE_APPT_STATES))).scalars().all()
        for a in active:
            uses = a.interpreter_pool == p.id
            if not uses and p.kind == "equipment":
                ref = session.get(Referral, a.referral_id)
                uses = bool(ref and p.id in (ref.equipment or []))
            if uses:
                pool.bookings.append(S.Interval(a.start, a.end))
        if p.kind == "interpreter":
            interp = pool
        else:
            equip[p.id] = pool
    return interp, equip


def norm_clinicians(cs: list[S.Clinician]) -> list[tuple]:
    return sorted(
        (c.id, c.credential, c.languages, c.service_areas, tuple(c.shifts), c.home_base,
         tuple(sorted((b.interval.start, b.interval.end, b.location) for b in c.busy)))
        for c in cs)


def norm_pools(pools) -> tuple:
    interp, equip = pools
    one = lambda p: None if p is None else (p.id, p.capacity, tuple(sorted((i.start, i.end) for i in p.bookings)))  # noqa: E731
    return one(interp), tuple(sorted((k, one(v)) for k, v in equip.items()))


# ---- data -------------------------------------------------------------------------------------------------------------------------
def populate(session: Session, *, clinicians: int, appointments: int, seed: int = 7) -> list[str]:
    """Tenant t1 (and a little in t2). Returns the ids of the appointments written for t1."""
    rng = random.Random(seed)
    for t in ("t1", "t2"):
        session.add(M.Tenant(id=t, name=t))
    session.flush()
    shifts = [[(DAY0 + timedelta(days=d)).isoformat(), (DAY0 + timedelta(days=d, hours=8)).isoformat()] for d in range(5)]
    for i in range(clinicians):
        session.add(Clinician(
            id=f"c{i:03d}", tenant_id="t1", user_subject=f"u{i}", languages=["en", "es"][: 1 + i % 2], service_areas=["north", "south"][: 1 + i % 2],
            scope=["skilled_visit"], license_state="NY", license_ref=f"pv-{i}", license_expires=date(2027, 12, 31),
            license_verified=date(2026, 9, 1), shifts=shifts, home_base="depot"))
    session.add(Clinician(id="other-c", tenant_id="t2", user_subject="ux", languages=["en"], service_areas=["north"], scope=["skilled_visit"],
                          license_state="NY", license_ref="pv-x", license_expires=date(2027, 12, 31), license_verified=date(2026, 9, 1),
                          shifts=shifts, home_base="depot"))
    for pid, kind, cap in (("interp-es", "interpreter", 2), ("eq-a", "equipment", 1), ("eq-b", "equipment", 2)):
        session.add(ResourcePool(id=pid, tenant_id="t1", kind=kind, capacity=cap))
    session.add(ResourcePool(id="eq-t2", tenant_id="t2", kind="equipment", capacity=1))
    nref = max(5, appointments // 2)
    for i in range(nref):
        session.add(Referral(id=f"r{i:03d}", tenant_id="t1", source_ref=f"s{i}", patient_ref=f"p{i}", service="skilled_visit", region="north",
                             patient_location=f"loc-{i}", equipment=rng.sample(["eq-a", "eq-b"], k=rng.choice((0, 1, 2)))))
    session.add(Referral(id="r-t2", tenant_id="t2", source_ref="sx", patient_ref="px", service="skilled_visit", region="north", patient_location="loc-t2"))
    session.flush()
    ids = []
    for i in range(appointments):
        start = DAY0 + timedelta(days=rng.randrange(5), minutes=30 * rng.randrange(14))
        session.add(Appointment(
            id=f"a{i:04d}", tenant_id="t1", referral_id=f"r{rng.randrange(nref):03d}", clinician_id=f"c{rng.randrange(clinicians):03d}",
            start=start, end=start + timedelta(minutes=30), state=rng.choice(STATES), referral_version_at_booking=1,
            interpreter_pool=rng.choice((None, None, "interp-es"))))
        ids.append(f"a{i:04d}")
    session.flush()
    return ids


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    M.Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


# ---- same answers -----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("clinicians", "appointments", "seed"), [(1, 0, 1), (4, 3, 2), (12, 40, 7), (12, 40, 8), (30, 90, 9)])
def test_the_clinicians_and_their_busy_times_are_what_the_old_code_built(db, clinicians, appointments, seed):
    populate(db, clinicians=clinicians, appointments=appointments, seed=seed)
    assert norm_clinicians(SV.build_clinicians(db, "t1")) == norm_clinicians(legacy_clinicians(db, "t1"))
    if appointments >= 40:
        assert any(c.busy for c in SV.build_clinicians(db, "t1")), "the data does exercise busy times"


@pytest.mark.parametrize("seed", [1, 7, 8, 21])
def test_the_pools_and_their_bookings_are_what_the_old_code_built(db, seed):
    populate(db, clinicians=10, appointments=60, seed=seed)
    got, want = norm_pools(SV.build_pools(db, "t1")), norm_pools(legacy_pools(db, "t1"))
    assert got == want
    assert want[0] is not None and len(want[1]) == 2 and want[0][2], "an interpreter pool with bookings and two equipment pools"


def test_one_excluded_appointment_is_left_out_of_its_clinicians_busy_times(db):
    ids = populate(db, clinicians=6, appointments=40)
    active = [a for a in ids if db.get(Appointment, a).state in ACTIVE_APPT_STATES]
    for a in (active[0], active[-1], "no-such-appointment"):
        assert norm_clinicians(SV.build_clinicians(db, "t1", exclude_appointment=a)) == norm_clinicians(legacy_clinicians(db, "t1", a))
    assert norm_clinicians(SV.build_clinicians(db, "t1", exclude_appointment=active[0])) != norm_clinicians(SV.build_clinicians(db, "t1"))


def test_an_appointment_whose_referral_cannot_be_found_is_busy_at_an_unknown_place(db):
    populate(db, clinicians=2, appointments=0)
    db.add(Appointment(id="orphan", tenant_id="t1", referral_id="gone", clinician_id="c000", start=DAY0, end=DAY0 + timedelta(hours=1),
                       state="source_confirmed", referral_version_at_booking=1))
    db.flush()
    busy = {c.id: c.busy for c in SV.build_clinicians(db, "t1")}["c000"]
    assert [b.location for b in busy] == ["unknown"]
    assert norm_clinicians(SV.build_clinicians(db, "t1")) == norm_clinicians(legacy_clinicians(db, "t1"))


def test_another_tenants_referral_is_never_read_for_a_location(db):
    """The old code looked a referral up by id alone. Now a referral of another tenant counts as not found (as row-level security
    already made it on PostgreSQL), so its place is never used. The API cannot produce this row; this pins the safer behaviour."""
    populate(db, clinicians=2, appointments=0)
    db.add(Appointment(id="cross", tenant_id="t1", referral_id="r-t2", clinician_id="c000", start=DAY0, end=DAY0 + timedelta(hours=1),
                       state="source_confirmed", referral_version_at_booking=1))
    db.flush()
    assert [b.location for c in SV.build_clinicians(db, "t1") for b in c.busy] == ["unknown"]
    interp, equip = SV.build_pools(db, "t1")
    assert "eq-t2" not in equip


def test_only_one_clinician_can_be_asked_for_and_other_tenants_are_not_returned(db):
    populate(db, clinicians=8, appointments=30)
    everyone = {c.id: c for c in SV.build_clinicians(db, "t1")}
    one = SV.build_clinicians(db, "t1", only="c003")
    assert [c.id for c in one] == ["c003"] and norm_clinicians(one) == norm_clinicians([everyone["c003"]])
    assert SV.build_clinicians(db, "t1", only="other-c") == [] and SV.build_clinicians(db, "t1", only="nobody") == []
    assert "other-c" not in everyone


def test_active_rows_can_be_shared_between_the_builders(db):
    populate(db, clinicians=8, appointments=50)
    active = SV.load_active_appointments(db, "t1")
    assert norm_clinicians(SV.build_clinicians(db, "t1", active=active)) == norm_clinicians(legacy_clinicians(db, "t1"))
    assert norm_pools(SV.build_pools(db, "t1", active=active)) == norm_pools(legacy_pools(db, "t1"))


# ---- a fixed number of queries ------------------------------------------------------------------------------------------------------
class Counter:
    def __init__(self, engine) -> None:
        self.n = 0
        self.engine = engine

    def __enter__(self):
        event.listen(self.engine, "before_cursor_execute", self._hit)
        return self

    def __exit__(self, *exc) -> None:
        event.remove(self.engine, "before_cursor_execute", self._hit)

    def _hit(self, *a) -> None:
        self.n += 1


def statements(db: Session, fn) -> int:
    db.flush()
    db.expire_all()
    with Counter(db.get_bind()) as c:
        fn()
    return c.n


def test_building_the_scheduling_inputs_takes_the_same_queries_for_3_clinicians_as_for_60(db):
    populate(db, clinicians=3, appointments=6)
    small = statements(db, lambda: (SV.build_clinicians(db, "t1"), SV.build_pools(db, "t1")))
    db.rollback()
    db.execute(Appointment.__table__.delete())
    db.execute(Referral.__table__.delete())
    db.execute(Clinician.__table__.delete())
    db.execute(ResourcePool.__table__.delete())
    db.execute(M.Tenant.__table__.delete())
    db.commit()
    populate(db, clinicians=60, appointments=120)
    large = statements(db, lambda: (SV.build_clinicians(db, "t1"), SV.build_pools(db, "t1")))
    assert small == large, f"queries grew with the data: {small} for 3 clinicians, {large} for 60"
    assert large <= 5


def test_a_slots_read_takes_the_same_queries_with_a_big_roster_and_many_appointments():
    def count(extra: bool) -> int:
        env = Env()
        env.init()
        if extra:
            with env.session() as s:
                loadseed.seed_volume(s, "t1", referrals=40, clinicians=60, now=NOW)
                s.commit()
        with env.session() as s:
            eng = s.get_bind()
        n = 0

        def hit(*a) -> None:
            nonlocal n
            n += 1

        env.call("GET", "/referrals/S-101/slots")  # warm anything one-off (imports, caches)
        event.listen(eng, "before_cursor_execute", hit)
        try:
            r = env.call("GET", "/referrals/S-101/slots")
        finally:
            event.remove(eng, "before_cursor_execute", hit)
        assert r.status_code == 200
        return n

    small, large = count(False), count(True)
    assert small == large, f"queries grew with the roster: {small} with the standard seed, {large} with 60 more clinicians"


def test_booking_takes_the_same_queries_with_a_big_roster():
    def count(extra: bool) -> int:
        env = Env()
        env.init()
        if extra:
            with env.session() as s:
                loadseed.seed_volume(s, "t1", referrals=40, clinicians=60, now=NOW)
                s.commit()
        slot = env.first_slot("S-101", "C-1")
        with env.session() as s:
            eng = s.get_bind()
        n = 0

        def hit(*a) -> None:
            nonlocal n
            n += 1

        event.listen(eng, "before_cursor_execute", hit)
        try:
            r = env.book("S-101", slot)
        finally:
            event.remove(eng, "before_cursor_execute", hit)
        assert r.status_code in (200, 201, 202), r.json()
        return n

    small, large = count(False), count(True)
    assert small == large, f"queries grew with the roster: {small} with the standard seed, {large} with 60 more clinicians"
