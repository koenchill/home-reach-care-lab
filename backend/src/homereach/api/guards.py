"""Request guards enforced at the API (doc section 4 gap fill): uploads blocked, bodies bounded, raw clinical-note and
direct-identifier fields rejected, origin checked for mutations, no-store on every response, server-generated request IDs.
The absence of an upload screen is NOT the control; these checks are."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlparse

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from homereach.domain.errors import HTTP_STATUS, ProblemCode
from homereach.observability.redaction import contains_phi_like

from .oidc import BACKCHANNEL_LOGOUT_PATH
from .settings import Settings

FORBIDDEN_KEYS = re.compile(
    r"^(notes?|clinical_notes?|raw_notes?|chart_notes?|free_text|diagnos\w*|ssn|social_security\w*|dob|date_of_birth|birth_?date|"
    r"first_name|last_name|full_name|patient_name|name|address|street\w*|phone\w*|email|mrn|medical_record\w*|document|"
    r"file|attachment|upload|image|scan)$",
    re.I,
)
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}

SECURITY_HEADERS = {
    "cache-control": "no-store",
    "pragma": "no-cache",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "content-security-policy": "default-src 'self'; script-src 'self'; frame-ancestors 'none'",
    "permissions-policy": "geolocation=(), camera=(), microphone=()",
}


def envelope(code: ProblemCode, message: str, request_id: str, details: dict | None = None) -> dict:
    return {"error": {"code": code.value, "message": message, "details": details or {}, "requestId": request_id}}


def _scan(value: Any, max_chars: int, path: str = "") -> tuple[ProblemCode, str] | None:
    if isinstance(value, dict):
        for k, v in value.items():
            if FORBIDDEN_KEYS.match(str(k)):
                return ProblemCode.PHI_FIELD_REJECTED, f"field '{k}' is not accepted (raw notes and direct identifiers are rejected)"
            if (r := _scan(v, max_chars, f"{path}.{k}")) is not None:
                return r
    elif isinstance(value, list):
        for v in value:
            if (r := _scan(v, max_chars, path)) is not None:
                return r
    elif isinstance(value, str):
        if len(value) > max_chars:
            return ProblemCode.PAYLOAD_TOO_LARGE, f"string at '{path}' exceeds {max_chars} characters"
        if contains_phi_like(value):
            return ProblemCode.PHI_FIELD_REJECTED, f"value at '{path}' looks like a direct identifier"
    return None


class GuardMiddleware:
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.s = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = f"req-{uuid.uuid4().hex[:16]}"  # always server generated
        scope.setdefault("state", {})["request_id"] = request_id
        headers = {k.decode().lower(): v.decode("latin-1") for k, v in scope["headers"]}
        method = scope["method"]

        async def reject(code: ProblemCode, message: str, details: dict | None = None) -> None:
            resp = JSONResponse(envelope(code, message, request_id, details), status_code=HTTP_STATUS[code],
                                headers={**SECURITY_HEADERS, "x-request-id": request_id})
            await resp(scope, receive, send)

        if method in MUTATING:
            origin = headers.get("origin")
            if origin and not self._origin_ok(origin, headers.get("host", "")):
                await reject(ProblemCode.ORIGIN_REJECTED, "origin rejected")
                return
            ctype = headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype.startswith("multipart/") or ctype == "application/octet-stream":
                await reject(ProblemCode.UPLOAD_REJECTED, "file uploads are not accepted")
                return
            declared = headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > self.s.max_body_bytes:
                await reject(ProblemCode.PAYLOAD_TOO_LARGE, "payload too large")
                return
            body = b""
            more = True
            while more:
                msg = await receive()
                if msg["type"] == "http.disconnect":
                    return
                body += msg.get("body", b"")
                more = msg.get("more_body", False)
                if len(body) > self.s.max_body_bytes:
                    await reject(ProblemCode.PAYLOAD_TOO_LARGE, "payload too large")
                    return
            # The identity provider posts a logout token as a form, not JSON. It is not scanned: it is a signed token,
            # and the route checks the signature. Every other mutating request stays JSON-only.
            form_logout = scope.get("path") == BACKCHANNEL_LOGOUT_PATH and ctype == "application/x-www-form-urlencoded"
            if scope.get("path") == BACKCHANNEL_LOGOUT_PATH and body and not form_logout:
                await reject(ProblemCode.UNSUPPORTED_MEDIA_TYPE, "content type must be application/x-www-form-urlencoded")
                return
            if form_logout:
                scope["state"]["form_body"] = body
            if body and not form_logout:
                if ctype != "application/json":
                    await reject(ProblemCode.UNSUPPORTED_MEDIA_TYPE, "content type must be application/json")
                    return
                try:
                    parsed = json.loads(body)
                except (ValueError, UnicodeDecodeError):
                    await reject(ProblemCode.VALIDATION_ERROR, "malformed JSON")
                    return
                if (found := _scan(parsed, self.s.max_string_chars)) is not None:
                    await reject(found[0], found[1])
                    return
            replayed = False

            async def replay() -> Message:
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await receive()

            downstream_receive: Receive = replay
        else:
            downstream_receive = receive

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                hdrs = [(k, v) for k, v in message.get("headers", []) if k.decode().lower() not in SECURITY_HEADERS]
                for k, v in {**SECURITY_HEADERS, "x-request-id": request_id}.items():
                    hdrs.append((k.encode(), v.encode()))
                message = {**message, "headers": hdrs}
            await send(message)

        await self.app(scope, downstream_receive, send_wrapper)

    def _origin_ok(self, origin: str, host: str) -> bool:
        parsed = urlparse(origin)
        return origin in self.s.allowed_origins or (bool(parsed.netloc) and parsed.netloc == host)


class RateLimiter:
    """Per-user sliding-window limiter. Returns retry-after seconds when exceeded."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._hits: dict[tuple[str, str, str], list[float]] = {}
        self._clock = clock

    def check(self, tenant: str, subject: str, bucket: str, limit: int, window: float = 60.0) -> int | None:
        now = self._clock()
        key = (tenant, subject, bucket)
        hits = [t for t in self._hits.get(key, []) if now - t < window]
        if len(hits) >= limit:
            self._hits[key] = hits
            return max(1, int(window - (now - hits[0])) + 1)
        hits.append(now)
        self._hits[key] = hits
        return None


Handler = Callable[..., Awaitable[Any]]
