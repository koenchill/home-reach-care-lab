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
from datetime import datetime
from typing import Protocol

from homereach.domain.errors import DomainError, ProblemCode
from homereach.policy import Principal
from homereach.policy.matrix import JobClaim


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


def encode_claim(claim: JobClaim) -> str:
    """Wire form of a signed job claim (header `X-Job-Claim`)."""
    return _b64(json.dumps({"job_id": claim.job_id, "tenant_id": claim.tenant_id, "command": claim.command,
                            "expires_at": claim.expires_at.isoformat(), "signature": claim.signature,
                            "epoch": claim.epoch, "kid": claim.kid},
                           separators=(",", ":"), sort_keys=True).encode())


def decode_claim(header: str) -> JobClaim:
    try:
        d = json.loads(_unb64(header))
        exp = datetime.fromisoformat(d["expires_at"])
        if exp.tzinfo is None:
            raise ValueError("naive expiry")
        epoch = d.get("epoch", 0)
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise ValueError("bad epoch")
        kid = d.get("kid", "")
        if not isinstance(kid, str) or len(kid) > 32:
            raise ValueError("bad key id")
        return JobClaim(str(d["job_id"]), str(d["tenant_id"]), str(d["command"]), exp, str(d["signature"]), epoch, kid)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise DomainError(ProblemCode.AUTHENTICATION_REQUIRED, "invalid job claim") from None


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
        jti = claims.get("jti")
        idp_jti = jti if isinstance(jti, str) and jti and len(jti) <= 256 and not any(ord(c) < 32 for c in jti) else None
        revoked = claims["sub"] in self.revoked or idp_jti in self.revoked
        return Principal(
            subject=claims["sub"], tenant_id=claims["tenant"], roles=frozenset(claims["roles"]),
            kind="machine" if "system" in claims["roles"] else "human", session_revoked=revoked, idp_jti=idp_jti,
        )
