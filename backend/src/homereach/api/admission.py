"""Admission control (OPS-10): work on at most `limit` requests at once; let the rest wait briefly, then refuse them with 503 `server_busy`.

Why it exists. A request opens its database transaction in a dependency and runs its handler in a worker thread. Without a cap, a burst
admits more requests than the pool has connections: the first ones hold a connection while they wait for a worker thread, the later
ones occupy the worker threads while they wait for a connection, and nobody can finish (measured: every request timed out, for as long as
the arrival rate stayed above capacity, and the process answered no health check either). With the cap, waiting happens here, in the
event loop, holding neither a connection nor a thread, and the overflow is shed in a bounded time.

Probes (`/healthz`, `/readyz`) and `/metrics` are not counted, so an overloaded instance still answers them and still reports that it is
overloaded. A refused request is a 503: it counts against the availability objective, honestly, because the person did not get an answer.
"""

from __future__ import annotations

import asyncio
import weakref

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from homereach.domain.errors import HTTP_STATUS, ProblemCode

from .guards import envelope

EXEMPT_PATHS = frozenset({"/healthz", "/readyz", "/metrics"})
RETRY_AFTER_SECONDS = "1"


class AdmissionMiddleware:
    def __init__(self, app: ASGIApp, limit: int, wait_seconds: float) -> None:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        self.app = app
        self.limit = limit
        self.wait = max(0.0, wait_seconds)
        # One semaphore per event loop. A server has one loop, so this is one semaphore; the test client starts a loop per request,
        # and a semaphore that has waited in one loop cannot be used in another.
        self._slots: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = weakref.WeakKeyDictionary()
        self.refused = 0

    def _semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        sem = self._slots.get(loop)
        if sem is None:
            sem = self._slots[loop] = asyncio.Semaphore(self.limit)
        return sem

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return
        slots = self._semaphore()
        if slots.locked():  # no room now: wait a bounded time (not when there is room, whatever the wait is set to)
            try:
                await asyncio.wait_for(slots.acquire(), timeout=self.wait)
            except TimeoutError:
                self.refused += 1
                request_id = scope.get("state", {}).get("request_id", "req-unknown")
                body = envelope(ProblemCode.SERVER_BUSY, "the service is busy; try again in a moment", request_id)
                await JSONResponse(body, status_code=HTTP_STATUS[ProblemCode.SERVER_BUSY],
                                   headers={"retry-after": RETRY_AFTER_SECONDS})(scope, receive, send)
                return
        else:
            await slots.acquire()  # does not suspend: there is room
        try:
            await self.app(scope, receive, send)
        finally:
            slots.release()
