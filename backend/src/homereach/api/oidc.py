"""OIDC bearer-token identity (ID-1). See docs/adr/0004-oidc-identity.md.

Validates ID/access tokens issued by the organisation's identity provider and maps them to a `Principal`. The provider owns
authentication, MFA and conditional access; this module only decides whether a presented token is acceptable *here*:

- signature against the issuer's published keys (JWKS), with an allow-list of asymmetric algorithms (never `none`, never HS*)
- issuer, audience, expiry, not-before and issued-at with a small clock-skew allowance, and a cap on total token lifetime
- an MFA assertion (`amr`) when required
- tenant and roles come from claims; roles go through an explicit map to internal roles, so an unknown group grants nothing and
  the IdP can never mint the machine-only `system` role

Every rejection reaches the client as the same generic 401. The reason code goes to the server log and to
`homereach_identity_rejections_total`, never into the response, and never the token or the claims.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import jwt
from jwt import PyJWK, PyJWKSet

from homereach.domain import roles as R
from homereach.domain.errors import DomainError, ProblemCode
from homereach.policy import Principal

log = logging.getLogger("homereach.identity")

ASYMMETRIC_ALGORITHMS = frozenset({"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"})
GENERIC_FAILURE = "invalid or expired credentials"
MAX_TOKEN_CHARS = 8192
MAX_LOGOUT_ID = 256
TENANT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
REQUIRED_CLAIMS = ("exp", "iat", "sub", "iss", "aud")
# Reason codes an access-token refusal may carry. Anything else is reported as "other", so a label cannot grow without a code change.
AUTH_REJECTION_REASONS = frozenset({
    "algorithm_not_allowed", "audience", "bad_roles", "bad_subject", "bad_tenant", "bad_time_claim", "bad_token_size",
    "expired", "issued_in_future", "issuer", "jwks_unavailable", "lifetime_too_long", "malformed", "mfa_required",
    "missing_claim", "no_kid", "not_yet_valid", "signature_or_format", "unknown_kid",
})
LOGOUT_CLAIMS = ("exp", "iat", "iss", "aud", "jti", "events")
# OpenID Connect Back-Channel Logout 1.0. The member's value must be an empty object.
LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"
BACKCHANNEL_LOGOUT_PATH = "/api/v1/oidc/backchannel-logout"


class Reject(Exception):
    """Internal: carries a reason code for the log. Never shown to the caller."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class LogoutNotice:
    """What a valid logout token asks us to end. The token itself is not kept."""

    jti: str
    subject: str | None
    session_id: str | None
    expires_at: float


def _optional_opaque(value: Any) -> str | None:
    """A session or token id worth storing. Anything else is ignored, not a reason to refuse the access token."""
    if not isinstance(value, str) or not value or len(value) > MAX_LOGOUT_ID or any(ord(c) < 32 for c in value):
        return None
    return value


def _opaque_id(value: Any, reason: str) -> str:
    """A session id, subject or token id we are willing to store: bounded text, no control characters."""
    got = _optional_opaque(value)
    if got is None:
        raise Reject(reason)
    return got


@dataclass(frozen=True)
class OidcConfig:
    issuer: str
    audience: str
    jwks_url: str
    role_map: Mapping[str, str]  # identity-provider group/role value -> internal human role
    algorithms: tuple[str, ...] = ("RS256", "ES256")
    tenant_claim: str = "tenant"
    roles_claim: str = "roles"
    require_mfa: bool = True
    mfa_amr: frozenset[str] = frozenset({"mfa"})
    leeway_seconds: int = 60
    max_token_lifetime_seconds: int = 3600
    jwks_ttl_seconds: int = 600
    jwks_min_refresh_seconds: int = 30
    jwks_max_stale_seconds: int = 86400

    def __post_init__(self) -> None:
        problems = self.problems()
        if problems:
            raise ValueError("; ".join(problems))

    def problems(self) -> list[str]:
        p: list[str] = []
        for name in ("issuer", "audience", "jwks_url", "tenant_claim", "roles_claim"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                p.append(f"oidc {name} is required")
        if not self.algorithms or not set(self.algorithms) <= ASYMMETRIC_ALGORITHMS:
            p.append(f"oidc algorithms must be a non-empty subset of {', '.join(sorted(ASYMMETRIC_ALGORITHMS))}")
        if not self.role_map:
            p.append("oidc role map is empty: nobody would receive any role")
        for src, dst in self.role_map.items():
            if not isinstance(src, str) or not src.strip():
                p.append("oidc role map has an empty identity-provider value")
            if dst not in R.HUMAN_ROLES:
                p.append(f"oidc role map targets '{dst}', which is not a human role (the machine role cannot be granted by the identity provider)")
        if not 0 <= self.leeway_seconds <= 300:
            p.append("oidc leeway must be between 0 and 300 seconds")
        if not 60 <= self.max_token_lifetime_seconds <= 86400:
            p.append("oidc max token lifetime must be between 60 and 86400 seconds")
        if self.require_mfa and not self.mfa_amr:
            p.append("oidc mfa amr values are required when MFA is required")
        return p


# ---- JWKS ---------------------------------------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # a key endpoint that redirects is misconfigured or hostile
        return None


def fetch_jwks(url: str, *, allow_http: bool = False, timeout: float = 3.0, max_bytes: int = 256 * 1024) -> dict:
    """Fetch the key set. HTTPS only (HTTP only for a local development provider), no redirects, bounded time and size."""
    parsed = urlparse(url)
    if parsed.scheme != "https" and not (allow_http and parsed.scheme == "http"):
        raise ValueError("jwks url must use https")
    if not parsed.hostname:
        raise ValueError("jwks url has no host")
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"Accept": "application/json"})  # scheme checked above
    with opener.open(req, timeout=timeout) as resp:
        body = resp.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ValueError("jwks response too large")
    data = json.loads(body)
    if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
        raise ValueError("jwks response has no key list")
    return data


class JwksCache:
    """Keeps the provider's keys, handles rotation, and cannot be turned into a request amplifier.

    - Keys are refreshed after `ttl`. An unknown `kid` triggers at most one refresh per `min_refresh` seconds, so a flood of
      tokens with random key ids costs one fetch per interval, not one per request.
    - If a refresh fails, the cached keys keep working for `max_stale` seconds (an identity-provider outage does not sign
      everyone out), after which verification fails closed.
    """

    def __init__(self, fetch: Callable[[], dict], ttl: float = 600, min_refresh: float = 30, max_stale: float = 86400,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._fetch, self._ttl, self._min_refresh, self._max_stale, self._clock = fetch, ttl, min_refresh, max_stale, clock
        self._keys: dict[str, PyJWK] = {}
        self._loaded_at: float | None = None
        self._last_attempt: float | None = None
        self._lock = threading.Lock()

    def _refresh(self, now: float) -> None:
        self._last_attempt = now
        try:
            keys = {}
            for jwk in PyJWKSet.from_dict(self._fetch()).keys:
                if jwk.key_id and jwk.public_key_use in (None, "sig"):
                    keys[jwk.key_id] = jwk
            if not keys:
                raise ValueError("no usable signing keys")
            self._keys, self._loaded_at = keys, now
        except Exception as exc:  # keep serving cached keys; report the type only
            log.error("jwks refresh failed (%s)", type(exc).__name__)

    def _may_refresh(self, now: float) -> bool:
        return self._last_attempt is None or now - self._last_attempt >= self._min_refresh

    def key_for(self, kid: str) -> PyJWK:
        with self._lock:
            now = self._clock()
            if self._loaded_at is not None and now - self._loaded_at > self._max_stale:
                self._keys, self._loaded_at = {}, None  # too old to trust: fail closed
            expired = self._loaded_at is None or now - self._loaded_at > self._ttl
            if (expired or kid not in self._keys) and self._may_refresh(now):
                self._refresh(now)
            key = self._keys.get(kid)
            if key is None:
                raise Reject("unknown_kid" if self._keys else "jwks_unavailable")
            return key


# ---- identity -----------------------------------------------------------------------------------------------------
def rejection_reason(reason: str) -> str:
    """The label for a refused access token. Unknown codes collapse to one value so the metric stays a fixed set."""
    return reason if reason in AUTH_REJECTION_REASONS else "other"


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise DomainError(ProblemCode.AUTHENTICATION_REQUIRED, "authentication required")
    return authorization.split(" ", 1)[1].strip()


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise Reject("bad_time_claim")
    return float(value)


@dataclass
class OidcIdentity:
    config: OidcConfig
    jwks: JwksCache
    revoked: set[str] = field(default_factory=set)  # revoked subjects, token ids (jti) or session ids (sid)
    clock: Callable[[], float] = time.time
    on_rejection: Callable[[str], None] | None = None  # reason code only; wired to the process counter when the app builds this

    def authenticate(self, authorization: str | None) -> Principal:
        token = _bearer(authorization)
        try:
            claims = self._verify(token)
            return self._principal(claims)
        except Reject as r:
            log.info("oidc rejected: %s", r.reason)
            if self.on_rejection is not None:
                self.on_rejection(rejection_reason(r.reason))
            raise DomainError(ProblemCode.AUTHENTICATION_REQUIRED, GENERIC_FAILURE) from None

    # -- verification
    def _signing_key(self, token: str) -> tuple[str, Any]:
        if not token or len(token) > MAX_TOKEN_CHARS:
            raise Reject("bad_token_size")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise Reject("malformed") from None
        alg, kid = header.get("alg"), header.get("kid")
        if alg not in self.config.algorithms:
            raise Reject("algorithm_not_allowed")
        if not isinstance(kid, str) or not kid:
            raise Reject("no_kid")
        return alg, self.jwks.key_for(kid)

    def _decode(self, token: str, audience: str, required: tuple[str, ...]) -> dict[str, Any]:
        alg, key = self._signing_key(token)
        try:
            claims = jwt.decode(
                token, key.key, algorithms=[alg], audience=audience, issuer=self.config.issuer,
                options={"require": list(required), "verify_exp": False, "verify_nbf": False, "verify_iat": False},
            )
        except jwt.InvalidAudienceError:
            raise Reject("audience") from None
        except jwt.InvalidIssuerError:
            raise Reject("issuer") from None
        except jwt.MissingRequiredClaimError:
            raise Reject("missing_claim") from None
        except jwt.PyJWTError:
            raise Reject("signature_or_format") from None
        self._check_time(claims)
        return claims

    def _verify(self, token: str) -> dict[str, Any]:
        return self._decode(token, self.config.audience, REQUIRED_CLAIMS)

    def logout_notice(self, token: str, client_id: str) -> LogoutNotice:
        """Validate a back-channel logout token. Raises Reject; the reason is for the log, never the response.

        The audience is the browser client id, not the API audience. A token that carries `sid` ends that session; one
        that carries only `sub` ends every session for that person. `nonce` is forbidden by the spec.
        """
        claims = self._decode(token, client_id, LOGOUT_CLAIMS)
        if "nonce" in claims:
            raise Reject("nonce_not_allowed")
        events = claims.get("events")
        if not isinstance(events, dict) or events.get(LOGOUT_EVENT) != {}:
            raise Reject("bad_events")
        session_id = _opaque_id(claims["sid"], "bad_session") if "sid" in claims else None
        subject = _opaque_id(claims["sub"], "bad_subject") if "sub" in claims else None
        if session_id is None and subject is None:
            raise Reject("no_session")
        return LogoutNotice(
            jti=_opaque_id(claims.get("jti"), "bad_jti"), subject=subject, session_id=session_id,
            expires_at=_number(claims["exp"]),
        )

    def _check_time(self, claims: dict[str, Any]) -> None:
        cfg, now = self.config, self.clock()
        exp, iat = _number(claims["exp"]), _number(claims["iat"])
        if now - cfg.leeway_seconds >= exp:
            raise Reject("expired")
        if iat > now + cfg.leeway_seconds:
            raise Reject("issued_in_future")
        if "nbf" in claims and _number(claims["nbf"]) > now + cfg.leeway_seconds:
            raise Reject("not_yet_valid")
        if exp - iat > cfg.max_token_lifetime_seconds:
            raise Reject("lifetime_too_long")  # short lifetimes bound how long a revoked session could still work

    # -- mapping
    def _principal(self, claims: dict[str, Any]) -> Principal:
        cfg = self.config
        sub = claims["sub"]
        if not isinstance(sub, str) or not sub or len(sub) > 256 or any(ord(c) < 32 for c in sub):
            raise Reject("bad_subject")
        tenant = claims.get(cfg.tenant_claim)
        if not isinstance(tenant, str) or not TENANT_PATTERN.match(tenant):
            raise Reject("bad_tenant")
        if cfg.require_mfa:
            amr = claims.get("amr")
            if not isinstance(amr, list) or not cfg.mfa_amr.intersection(a for a in amr if isinstance(a, str)):
                raise Reject("mfa_required")
        raw_roles = claims.get(cfg.roles_claim, [])
        if isinstance(raw_roles, str):
            raw_roles = raw_roles.split()
        if not isinstance(raw_roles, list):
            raise Reject("bad_roles")
        roles = frozenset(cfg.role_map[r] for r in raw_roles if isinstance(r, str) and r in cfg.role_map)
        idp_sid = _optional_opaque(claims.get("sid"))
        idp_jti = _optional_opaque(claims.get("jti"))
        ids = {sub, *(str(claims[k]) for k in ("jti", "sid") if claims.get(k) is not None)}
        return Principal(
            subject=sub, tenant_id=tenant, roles=roles, kind="human", session_revoked=bool(ids & self.revoked),
            idp_sid=idp_sid, idp_jti=idp_jti,
        )


def identity_from_settings(settings: Any) -> OidcIdentity:
    """Build the provider from `Settings`. Raises ValueError for an unusable configuration (settings validation reports it)."""
    cfg = settings.oidc_config()
    jwks = JwksCache(
        lambda: fetch_jwks(cfg.jwks_url, allow_http=settings.env != "production"),
        ttl=cfg.jwks_ttl_seconds, min_refresh=cfg.jwks_min_refresh_seconds, max_stale=cfg.jwks_max_stale_seconds,
    )
    return OidcIdentity(cfg, jwks)
