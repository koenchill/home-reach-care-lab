"""Request metrics and one structured log line per request (OPS-5).

Outermost middleware, so it also sees what the guards reject (413, 415, 422 and so on) and what escapes as a 500. Labels are the
route *template* (`/api/v1/referrals/{referral_id}`), never the URL, so identifiers cannot become label values and the number of series
is bounded by the number of routes. A request that matched no route is counted as `unmatched`.

Probes (`/healthz`, `/readyz`, `/metrics`) are left out of the request counters and the log: they are the platform talking to itself,
and counting them would pad availability and flatter latency.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from homereach.observability.context import parse_traceparent
from homereach.observability.metrics import METHODS, AppMetrics

log = logging.getLogger("homereach")
PROBES = frozenset({"/healthz", "/readyz", "/metrics"})


class TelemetryMiddleware:
    def __init__(
        self, app: ASGIApp, metrics: AppMetrics, clock: Callable[[], float] = time.perf_counter
    ) -> None:
        self.app = app
        self.metrics = metrics
        self.clock = clock

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in PROBES:
            await self.app(scope, receive, send)
            return
        started = self.clock()
        status = 500  # what an exception that escapes the application turns into
        request_id = ""

        async def send_wrapper(message: Message) -> None:
            nonlocal status, request_id
            if message["type"] == "http.response.start":
                status = int(message["status"])
                for k, v in message.get("headers", []):
                    if k.decode().lower() == "x-request-id":
                        request_id = v.decode("latin-1")
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = max(0.0, self.clock() - started)
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            method = scope["method"] if scope["method"] in METHODS else "OTHER"
            self.metrics.requests.inc(method=method, route=route, status=str(status))
            self.metrics.duration.observe(elapsed, method=method, route=route)
            extra = {
                "request_id": request_id,
                "method": method,
                "route": route,
                "status": status,
                "duration_ms": round(elapsed * 1000, 1),
            }
            parsed = parse_traceparent(_header(scope, "traceparent"))
            if parsed is not None:
                extra["trace_id"], extra["span_id"] = parsed
            log.info("request", extra=extra)


def _header(scope: Scope, name: str) -> str:
    target = name.lower().encode()
    for key, value in scope.get("headers") or ():
        if key.lower() == target:
            return value.decode("latin-1")
    return ""
