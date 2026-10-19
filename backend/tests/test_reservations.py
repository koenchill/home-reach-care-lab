from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest

from homereach.domain.errors import DomainError, ProblemCode
from homereach.domain.reservations import CapacityLedger
from homereach.domain.scheduling import Interval

NOW = datetime(2026, 10, 20, 8, tzinfo=UTC)


def slot(h1=10, h2=11):
    return Interval(datetime(2026, 10, 20, h1, tzinfo=UTC), datetime(2026, 10, 20, h2, tzinfo=UTC))


def test_single_capacity_resource_cannot_double_book_under_race():
    led = CapacityLedger({"interp-es": 1, "C1": 1, "C2": 1})
    results, barrier = [], threading.Barrier(8)

    def worker(i: int) -> None:
        barrier.wait()
        try:
            led.reserve(f"h{i}", [f"C{1 + i % 2}", "interp-es"], slot(), NOW, timedelta(minutes=15))
            results.append("ok")
        except DomainError as e:
            results.append(e.code)

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count("ok") == 1
    assert results.count(ProblemCode.CAPACITY_UNAVAILABLE) == 7


def test_all_or_nothing_reservation():
    led = CapacityLedger({"C1": 1, "interp-es": 1})
    led.reserve("a", ["interp-es"], slot(), NOW, timedelta(minutes=15))
    with pytest.raises(DomainError):
        led.reserve("b", ["C1", "interp-es"], slot(), NOW, timedelta(minutes=15))
    led.reserve("c", ["C1"], slot(), NOW, timedelta(minutes=15))  # C1 must not have been stranded by the failed attempt


def test_replay_of_same_hold_id_is_idempotent():
    led = CapacityLedger({"C1": 1})
    h1 = led.reserve("a", ["C1"], slot(), NOW, timedelta(minutes=15))
    assert led.reserve("a", ["C1"], slot(), NOW, timedelta(minutes=15)) is h1


def test_expiry_then_cancellation_cannot_double_release_or_strand():
    led = CapacityLedger({"C1": 1})
    led.reserve("a", ["C1"], slot(), NOW, timedelta(minutes=15))
    assert led.expire_leases(NOW + timedelta(minutes=20)) == ["a"]
    assert led.get("a").state == "reconciling"
    with pytest.raises(DomainError):  # capacity is STILL held while reconciling
        led.reserve("b", ["C1"], slot(), NOW, timedelta(minutes=15))
    led.release("a")
    led.release("a")  # cancellation after expiry: idempotent
    assert led.get("a").released_count == 1
    led.reserve("b", ["C1"], slot(), NOW, timedelta(minutes=15))  # capacity is available exactly once


def test_timeout_then_remote_success_confirms_not_released():
    led = CapacityLedger({"C1": 1})
    led.reserve("a", ["C1"], slot(), NOW, timedelta(minutes=5))
    led.expire_leases(NOW + timedelta(minutes=10))
    assert led.reconcile("a", "EXT-1").state == "confirmed"
    with pytest.raises(DomainError):
        led.reserve("b", ["C1"], slot(), NOW, timedelta(minutes=5))


def test_reconcile_absent_releases():
    led = CapacityLedger({"C1": 1})
    led.reserve("a", ["C1"], slot(), NOW, timedelta(minutes=5))
    led.expire_leases(NOW + timedelta(minutes=10))
    assert led.reconcile("a", None).state == "released"
    led.reserve("b", ["C1"], slot(), NOW, timedelta(minutes=5))


def test_non_overlapping_slots_do_not_conflict():
    led = CapacityLedger({"C1": 1})
    led.reserve("a", ["C1"], slot(10, 11), NOW, timedelta(minutes=5))
    led.reserve("b", ["C1"], slot(11, 12), NOW, timedelta(minutes=5))
