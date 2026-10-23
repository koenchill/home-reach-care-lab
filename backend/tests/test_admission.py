"""Admission control (OPS-10): the cap, the bounded wait, what is exempt, and that nothing leaks when a request fails."""

from __future__ import annotations

import asyncio
import json

import pytest

from homereach.api.admission import AdmissionMiddleware
from homereach.domain.errors import ProblemCode

from .apihelp import Env


class Recorder:
    def __init__(self) -> None:
        self.status = None
        self.headers: dict[str, str] = {}
        self.body = b""

    async def send(self, message) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = {k.decode(): v.decode() for k, v in message["headers"]}
        else:
            self.body += message.get("body", b"")


async def _receive():
    return {"type": "http.request", "body": b"", "more_body": False}


def scope(path: str = "/api/v1/workspace") -> dict:
    return {"type": "http", "method": "GET", "path": path, "headers": [], "state": {"request_id": "req-test"}}


class Gate:
    """An ASGI app that holds each request until released, and records how many were inside at once."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.inside = 0
        self.peak = 0
        self.fail = False

    async def __call__(self, scope, receive, send) -> None:
        self.inside += 1
        self.peak = max(self.peak, self.inside)
        try:
            await self.release.wait()
            if self.fail:
                raise RuntimeError("handler failed")
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})
        finally:
            self.inside -= 1


async def fire(mw, path="/api/v1/workspace") -> Recorder:
    r = Recorder()
    try:
        await mw(scope(path), _receive, r.send)
    except RuntimeError:
        r.status = "raised"
    return r


def test_no_more_than_the_limit_are_worked_on_at_once_and_the_rest_are_refused_after_the_wait():
    async def go():
        gate = Gate()
        mw = AdmissionMiddleware(gate, limit=3, wait_seconds=0.05)
        tasks = [asyncio.create_task(fire(mw)) for _ in range(8)]
        await asyncio.sleep(0.2)  # the waiters give up
        refused = [t.result() for t in tasks if t.done()]
        gate.release.set()
        done = await asyncio.gather(*tasks)
        return gate, mw, refused, done

    gate, mw, refused, done = asyncio.run(go())
    assert gate.peak == 3
    assert len(refused) == 5 and all(r.status == 503 for r in refused)
    assert sum(r.status == 200 for r in done) == 3 and mw.refused == 5


def test_a_refusal_is_the_documented_problem_with_a_retry_hint_and_the_request_id():
    async def go():
        gate = Gate()
        mw = AdmissionMiddleware(gate, limit=1, wait_seconds=0.0)
        first = asyncio.create_task(fire(mw))
        await asyncio.sleep(0.01)
        second = await fire(mw)
        gate.release.set()
        await first
        return second

    r = asyncio.run(go())
    body = json.loads(r.body)
    assert r.status == 503 and r.headers["retry-after"] == "1"
    assert body["error"]["code"] == ProblemCode.SERVER_BUSY.value and body["error"]["requestId"] == "req-test"


def test_a_request_that_waits_is_admitted_when_room_appears_within_the_wait():
    async def go():
        gate = Gate()
        mw = AdmissionMiddleware(gate, limit=1, wait_seconds=2.0)
        first = asyncio.create_task(fire(mw))
        await asyncio.sleep(0.01)
        second = asyncio.create_task(fire(mw))
        await asyncio.sleep(0.05)
        assert not second.done()  # waiting, holding nothing
        gate.release.set()
        return await first, await second, gate

    a, b, gate = asyncio.run(go())
    assert (a.status, b.status) == (200, 200) and gate.peak == 1


def test_a_zero_wait_still_admits_when_there_is_room():
    async def go():
        gate = Gate()
        gate.release.set()
        mw = AdmissionMiddleware(gate, limit=2, wait_seconds=0.0)
        return [await fire(mw) for _ in range(5)]

    assert [r.status for r in asyncio.run(go())] == [200] * 5


def test_probes_and_metrics_are_not_counted_or_refused():
    async def go():
        gate = Gate()
        mw = AdmissionMiddleware(gate, limit=1, wait_seconds=0.0)
        busy = asyncio.create_task(fire(mw))
        await asyncio.sleep(0.01)
        probes = [asyncio.create_task(fire(mw, p)) for p in ("/healthz", "/readyz", "/metrics")]
        await asyncio.sleep(0.01)
        refused_api = await fire(mw)
        gate.release.set()
        return await asyncio.gather(busy, *probes), refused_api

    done, refused_api = asyncio.run(go())
    assert [r.status for r in done] == [200, 200, 200, 200] and refused_api.status == 503


def test_a_failing_handler_gives_its_place_back():
    async def go():
        gate = Gate()
        gate.fail = True
        gate.release.set()
        mw = AdmissionMiddleware(gate, limit=1, wait_seconds=0.0)
        failed = [await fire(mw) for _ in range(3)]  # each would be refused if the first had kept its place
        gate.fail = False
        return failed, await fire(mw)

    failed, ok = asyncio.run(go())
    assert [r.status for r in failed] == ["raised"] * 3 and ok.status == 200


def test_a_limit_below_one_is_a_programming_error():
    with pytest.raises(ValueError):
        AdmissionMiddleware(Gate(), limit=0, wait_seconds=1)


# ---- wired into the application ----------------------------------------------------------------------------------------
def test_the_application_has_the_cap_from_its_settings_and_ordinary_requests_are_unaffected():
    e = Env()
    e.init()
    assert e.settings.effective_max_inflight == 15  # half of a pool of 10 plus 20 overflow
    assert e.call("GET", "/workspace").status_code == 200
    assert e.client.get("/healthz").status_code == 200


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"db_pool_size": 0}, "HOMEREACH_DB_POOL_SIZE"),
        ({"db_max_overflow": -1}, "HOMEREACH_DB_POOL_SIZE"),
        ({"db_pool_timeout_seconds": 0}, "HOMEREACH_DB_POOL_SIZE"),
        ({"max_inflight": -1}, "must not be negative"),
        ({"admission_wait_seconds": -1}, "must not be negative"),
        ({"max_inflight": 16}, "at most half"),  # 16 x 2 is more than 10 + 20
    ],
)
def test_capacity_settings_are_checked_at_startup(kwargs, message):
    with pytest.raises(RuntimeError, match=message):
        Env(**kwargs).settings.validate_for_production()


def test_an_explicit_limit_at_half_the_pool_is_accepted_and_used():
    e = Env(max_inflight=15)
    e.settings.validate_for_production()
    assert e.settings.effective_max_inflight == 15
    assert Env(db_pool_size=2, db_max_overflow=1).settings.effective_max_inflight == 1  # never below one
