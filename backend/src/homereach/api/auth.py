"""Identity port. The server derives identity; the browser never supplies a tenant or owner id.

Production uses enterprise OIDC federation with MFA/conditional access (human gate H2.1). This module provides the port plus an
HS256 token implementation used for local development and tests. Tokens carry sub, tenant, roles and an expiry; revocation is
checked on every request."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from typing import Protocol

from homereach.domain.errors import DomainError, ProblemCode
from homereach.policy import Principal


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def mint_token(key: bytes, sub: str, tenant: str, roles: list[str], ttl_seconds: int = 3600, jti: str | None = None,
               now: float | None = None) -> str:
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(json.dumps(
        {"sub": sub, "tenant": tenant, "roles": roles, "exp": int((now or time.time()) + ttl_seconds), "jti": jti or sub},
        separators=(",", ":"), sort_keys=True).encode())
    sig = _b64(hmac.new(key, f"{header}.{payload}".encode(), hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"


class IdentityProvider(Protocol):
    def authenticate(self, authorization: str | None) -> Principal: ...


@dataclass
class HmacIdentity:
    key: bytes
    revoked: set[str] = field(default_factory=set)  # revoked subjects or token ids

    def authenticate(self, authorization: str | None) -> Principal:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise DomainError(ProblemCode.AUTHENTICATION_REQUIRED, "authentication required")
        token = authorization.split(" ", 1)[1].strip()
        try:
            h, p, s = token.split(".")
            expected = _b64(hmac.new(self.key, f"{h}.{p}".encode(), hashlib.sha256).digest())
            if not hmac.compare_digest(expected, s):
                raise ValueError("bad signature")
            claims = json.loads(_unb64(p))
            if claims["exp"] < time.time():
                raise ValueError("expired")
        except (ValueError, KeyError, json.JSONDecodeError):
            raise DomainError(ProblemCode.AUTHENTICATION_REQUIRED, "invalid or expired credentials") from None
        revoked = claims["sub"] in self.revoked or claims.get("jti") in self.revoked
        return Principal(
            subject=claims["sub"], tenant_id=claims["tenant"], roles=frozenset(claims["roles"]),
            kind="machine" if "system" in claims["roles"] else "human", session_revoked=revoked,
        )
