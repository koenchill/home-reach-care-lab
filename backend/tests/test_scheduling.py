from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from homereach.domain import scheduling as S
from homereach.domain.errors import DomainError
from homereach.domain.timeutil import local_to_utc, real_duration, to_local

TZ = "America/New_York"


def iv(h1, h2, day=(2026, 10, 20)):
    return S.Interval(datetime(*day, h1, tzinfo=UTC), datetime(*day, h2, tzinfo=UTC))


def cred(expires=date(2027, 1, 1), state="NY", scope=frozenset({"skilled_visit"})):
    return S.Credential(state, "ver-1", expires, date(2026, 9, 1), scope)


def clin(cid="C1", **kw):
    base = dict(
        id=cid, credential=cred(), languages=frozenset({"en"}), service_areas=frozenset({"north"}),
        shifts=[iv(9, 17)],
    )
    base.update(kw)
    return S.Clinician(**base)


def req(**kw):
    base = dict(
        referral_id="S-101", service="skilled_visit", duration=timedelta(minutes=60), patient_region="north",
        patient_location="p1", patient_state="NY", language="en", interpreter_ok=False, windows=[iv(9, 17)],
    )
    base.update(kw)
    return S.VisitRequest(**base)


TRAVEL = S.FixedBufferTravel(20)


def test_enumerates_feasible_slots_within_shift():
    res = S.enumerate_slots(req(), [clin()], TRAVEL)
    assert res.slots and res.slots[0].interval.start.hour == 9
    assert res.slots[-1].interval.end <= datetime(2026, 10, 20, 17, tzinfo=UTC)
    assert all(s.travel_version == "fixed-buffer-v1" and s.degraded_travel for s in res.slots)


def test_expired_credential_removes_all_slots():
    res = S.enumerate_slots(req(), [clin(credential=cred(expires=date(2026, 10, 1)))], TRAVEL)
    assert not res.slots and res.blocked[S.CREDENTIAL_EXPIRED] > 0


def test_out_of_state_license_is_hard_constraint():
    res = S.enumerate_slots(req(patient_state="NJ"), [clin()], TRAVEL)
    assert not res.slots and S.LICENSE_STATE in res.blocked


def test_skill_scope_and_geography():
    assert S.SKILL in S.enumerate_slots(req(service="wound_care"), [clin()], TRAVEL).blocked
    assert S.GEOGRAPHY in S.enumerate_slots(req(patient_region="south"), [clin()], TRAVEL).blocked


def test_language_needs_interpreter_with_capacity():
    r = req(language="es", interpreter_ok=True)
    pool = S.ResourcePool("interp-es", 1)
    res = S.enumerate_slots(r, [clin()], TRAVEL, interpreters=pool)
    assert res.slots and all(s.interpreter_pool == "interp-es" for s in res.slots)
    pool.bookings.append(iv(9, 17))
    res2 = S.enumerate_slots(r, [clin()], TRAVEL, interpreters=pool)
    assert not res2.slots and S.LANGUAGE in res2.blocked
    assert S.LANGUAGE in S.enumerate_slots(req(language="es"), [clin()], TRAVEL).blocked  # no interpreter allowed


def test_equipment_requires_pool_capacity():
    r = req(equipment=frozenset({"hoyer"}))
    assert S.EQUIPMENT in S.enumerate_slots(r, [clin()], TRAVEL).blocked
    pool = {"hoyer": S.ResourcePool("hoyer", 1)}
    assert S.enumerate_slots(r, [clin()], TRAVEL, equipment=pool).slots


def test_conflicts_breaks_and_travel_buffers():
    busy = S.Busy(iv(9, 11), "other")
    c = clin(busy=[busy], breaks=[iv(13, 14)])
    res = S.enumerate_slots(req(), [c], TRAVEL)
    starts = {s.interval.start.hour * 60 + s.interval.start.minute for s in res.slots}
    # visit ends 11:00 + 20 min travel => 11:20 earliest; first 15-minute grid point at/after that is 11:30
    assert min(starts) == 11 * 60 + 30 and 11 * 60 + 15 not in starts
    assert not any(13 * 60 - 59 <= m <= 13 * 60 + 59 for m in starts)  # nothing overlapping the 13-14 break
    assert S.CONFLICT in res.blocked and S.BREAK in res.blocked and S.TRAVEL in res.blocked


def test_travel_checked_to_next_appointment_too():
    c = clin(busy=[S.Busy(iv(12, 13), "other")])
    res = S.enumerate_slots(req(windows=[iv(10, 13)]), [c], TRAVEL)
    assert max(s.interval.end for s in res.slots) <= datetime(2026, 10, 20, 11, 40, tzinfo=UTC)


def test_patient_window_and_infeasible_is_explained():
    res = S.enumerate_slots(req(windows=[iv(6, 8)]), [clin()], TRAVEL)
    assert not res.slots and res.explanation and S.WINDOW in res.blocked
    res2 = S.enumerate_slots(req(duration=timedelta(hours=10)), [clin()], TRAVEL)
    assert not res2.slots and S.SHIFT in res2.blocked
    assert S.NO_CLINICIANS in S.enumerate_slots(req(), [], TRAVEL).blocked


def test_naive_datetimes_rejected():
    with pytest.raises(DomainError):
        S.Interval(datetime(2026, 1, 1, 9), datetime(2026, 1, 1, 10))


def test_booking_recheck_detects_new_conflict():
    c = clin()
    slot = S.enumerate_slots(req(), [c], TRAVEL).slots[0]
    assert S.is_slot_still_feasible(slot, req(), c, TRAVEL) is None
    c.busy = [S.Busy(slot.interval, "x")]
    assert S.is_slot_still_feasible(slot, req(), c, TRAVEL) == S.CONFLICT


# ---- DST transition days -------------------------------------------------------------------------
def test_spring_forward_day_shift_is_seven_real_hours():
    start = local_to_utc(date(2026, 3, 8), time(0, 0), TZ)
    end = local_to_utc(date(2026, 3, 8), time(8, 0), TZ)
    assert real_duration(start, end) == timedelta(hours=7)


def test_fall_back_day_shift_is_nine_real_hours():
    start = local_to_utc(date(2026, 11, 1), time(0, 0), TZ)
    end = local_to_utc(date(2026, 11, 1), time(8, 0), TZ)
    assert real_duration(start, end) == timedelta(hours=9)


def test_nonexistent_local_time_rejected_and_roundtrip():
    with pytest.raises(DomainError):
        local_to_utc(date(2026, 3, 8), time(2, 30), TZ)
    dt = local_to_utc(date(2026, 3, 8), time(12, 0), TZ)
    assert to_local(dt, TZ).hour == 12 and to_local(dt, TZ).utcoffset() == timedelta(hours=-4)


def test_enumeration_on_dst_day_respects_real_duration():
    day = date(2026, 3, 8)
    shift = S.Interval(local_to_utc(day, time(0, 0), TZ), local_to_utc(day, time(8, 0), TZ))
    c = clin(shifts=[shift])
    r = req(duration=timedelta(hours=1), windows=[shift])
    res = S.enumerate_slots(r, [c], TRAVEL, step=timedelta(minutes=60))
    assert len(res.slots) == 7  # not 8: one wall-clock hour does not exist
