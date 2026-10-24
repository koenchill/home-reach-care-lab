"""ID-1: OIDC token validation against a mock identity provider."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import urllib.error

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from homereach.api.app import create_app
from homereach.api.oidc import (
    GENERIC_FAILURE,
    JwksCache,
    OidcConfig,
    OidcIdentity,
    fetch_jwks,
    rejection_reason,
)
from homereach.api.settings import Settings
from homereach.domain.errors import DomainError, ProblemCode

from .mock_idp import MockIdp, rsa_key, serve

ROLE_MAP = {"coordinators": "coordinator", "admins": "platform_admin", "privacy": "privacy_officer"}


class Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(idp: MockIdp, clock: Clock | None = None, **cfg) -> OidcIdentity:
    clock = clock or Clock()
    config = OidcConfig(issuer=idp.issuer, audience=idp.audience, jwks_url=f"{idp.issuer}/jwks.json", role_map=ROLE_MAP, **cfg)
    return OidcIdentity(config, JwksCache(idp.fetch, ttl=600, min_refresh=30, max_stale=3600, clock=clock), clock=lambda: idp.now)


@pytest.fixture()
def idp() -> MockIdp:
    return MockIdp(now=1_800_000_000.0)


@pytest.fixture()
def ident(idp) -> OidcIdentity:
    return make(idp)


def bearer(token: str) -> str:
    return f"Bearer {token}"


def reject(ident: OidcIdentity, token: str) -> None:
    with pytest.raises(DomainError) as e:
        ident.authenticate(bearer(token))
    assert e.value.code is ProblemCode.AUTHENTICATION_REQUIRED
    assert e.value.message == GENERIC_FAILURE  # the caller never learns which check failed


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


# ---- the happy path and mapping --------------------------------------------------------------------------------------
def test_valid_token_becomes_a_human_principal(idp, ident):
    p = ident.authenticate(bearer(idp.mint()))
    assert (p.subject, p.tenant_id, p.kind, p.session_revoked) == ("user-1", "t1", "human", False)
    assert p.roles == frozenset({"coordinator"})


def test_unmapped_roles_grant_nothing_and_missing_roles_is_empty(idp, ident):
    assert ident.authenticate(bearer(idp.mint(roles=["coordinators", "sales", "superuser"]))).roles == {"coordinator"}
    assert ident.authenticate(bearer(idp.mint(roles=["sales"]))).roles == frozenset()
    assert ident.authenticate(bearer(idp.mint(drop=("roles",)))).roles == frozenset()


def test_roles_may_arrive_as_a_space_separated_string(idp, ident):
    assert ident.authenticate(bearer(idp.mint(roles="coordinators privacy"))).roles == {"coordinator", "privacy_officer"}


def test_the_identity_provider_cannot_grant_the_machine_role(idp):
    with pytest.raises(ValueError, match="not a human role"):
        OidcConfig(issuer="https://i", audience="a", jwks_url="https://i/j", role_map={"robots": "system"})
    # and a token that asks for it by its internal name gets nothing, because only mapped values count
    assert make(idp).authenticate(bearer(idp.mint(roles=["system"]))).roles == frozenset()


def test_audience_may_be_a_list_that_contains_ours(idp, ident):
    assert ident.authenticate(bearer(idp.mint(aud=["other", idp.audience]))).subject == "user-1"


def test_es256_tokens_work(idp):
    idp.add_key("ec-1", alg="ES256")
    assert make(idp).authenticate(bearer(idp.mint(kid="ec-1"))).tenant_id == "t1"


def test_custom_claim_names(idp):
    ident = make(idp, tenant_claim="https://homereach.example/tenant", roles_claim="groups")
    token = idp.mint(**{"https://homereach.example/tenant": "t7", "groups": ["admins"]})
    p = ident.authenticate(bearer(token))
    assert (p.tenant_id, p.roles) == ("t7", frozenset({"platform_admin"}))


# ---- rejections ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("name", "kwargs"), [
    ("wrong issuer", {"iss": "https://evil.example"}),
    ("wrong audience", {"aud": "someone-else"}),
    ("audience list without ours", {"aud": ["a", "b"]}),
    ("expired", {"iat_offset": -2000, "ttl": 900}),
    ("not yet valid (nbf)", {"nbf": 1_800_000_000 + 3600}),
    ("issued in the future", {"iat_offset": 3600}),
    ("lifetime too long", {"ttl": 7200}),
    ("zero lifetime", {"ttl": 0, "iat_offset": -120}),
    ("tenant with path characters", {"tenant": "../etc"}),
    ("empty tenant", {"tenant": ""}),
    ("numeric tenant", {"tenant": 5}),
    ("overlong tenant", {"tenant": "t" * 64}),
    ("no MFA in amr", {"amr": ["pwd"]}),
    ("amr is a string", {"amr": "mfa"}),
    ("exp is a string", {"exp": "9999999999"}),
    ("exp is a boolean", {"exp": True}),
    ("control character in subject", {"sub": "user\n1"}),
    ("empty subject", {"sub": ""}),
    ("roles is not a list or string", {"roles": {"coordinators": True}}),
])
def test_rejected_tokens(idp, ident, name, kwargs):
    reject(ident, idp.mint(**kwargs))


@pytest.mark.parametrize("missing", ["exp", "iat", "sub", "iss", "aud", "tenant", "amr"])
def test_required_claims(idp, ident, missing):
    reject(ident, idp.mint(drop=(missing,)))


def test_clock_skew_is_tolerated_but_only_a_little(idp, ident):
    ident.authenticate(bearer(idp.mint(iat_offset=-930, ttl=900)))  # expired 30 seconds ago, within the 60 second leeway
    ident.authenticate(bearer(idp.mint(iat_offset=30)))  # issued 30 seconds in the future
    ident.authenticate(bearer(idp.mint(nbf=int(idp.now) + 30)))
    reject(ident, idp.mint(iat_offset=-1000, ttl=900))  # expired 100 seconds ago
    reject(ident, idp.mint(iat_offset=120))


def test_mfa_requirement_can_be_switched_off_outside_production(idp):
    ident = make(idp, require_mfa=False)
    assert ident.authenticate(bearer(idp.mint(drop=("amr",)))).subject == "user-1"


def test_tampered_payload_is_rejected(idp, ident):
    good = idp.mint().split(".")
    other = idp.mint(roles=["admins"], sub="attacker").split(".")
    reject(ident, ".".join([good[0], other[1], good[2]]))


def test_token_signed_by_another_key_is_rejected_even_with_a_known_kid(idp, ident):
    forged = idp.mint(kid="key-1", private=rsa_key("attacker"))
    reject(ident, forged)


def test_unknown_or_missing_kid_is_rejected(idp, ident):
    reject(ident, idp.mint(kid="nope", private=rsa_key("attacker")))
    claims = idp.claims()
    reject(ident, jwt.encode(claims, rsa_key("key-1"), algorithm="RS256"))  # no kid header


def test_alg_none_is_rejected(idp, ident):
    header = b64(json.dumps({"alg": "none", "kid": "key-1", "typ": "JWT"}).encode())
    reject(ident, f"{header}.{b64(json.dumps(idp.claims(roles=['admins'])).encode())}.")


def test_hmac_with_the_public_key_as_secret_is_rejected(idp, ident):
    """The classic algorithm-confusion attack: sign HS256 using the published public key as the shared secret."""
    pem = rsa_key("key-1").public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    header = b64(json.dumps({"alg": "HS256", "kid": "key-1", "typ": "JWT"}).encode())
    payload = b64(json.dumps(idp.claims(roles=["admins"])).encode())
    sig = b64(hmac.new(pem, f"{header}.{payload}".encode(), hashlib.sha256).digest())
    reject(ident, f"{header}.{payload}.{sig}")


def test_algorithm_outside_the_allow_list_is_rejected(idp):
    ident = make(idp, algorithms=("ES256",))  # the key is RSA
    reject(ident, idp.mint())


@pytest.mark.parametrize("token", ["", "a", "a.b", "a.b.c", "not a token", "x" * 9000, "....", "Bearer"])
def test_garbage_is_rejected(ident, token):
    reject(ident, token)


def test_missing_or_wrong_scheme_asks_for_authentication(ident):
    for header in (None, "", "Basic abc", "Token abc"):
        with pytest.raises(DomainError) as e:
            ident.authenticate(header)
        assert e.value.code is ProblemCode.AUTHENTICATION_REQUIRED and e.value.message == "authentication required"


def test_failures_log_a_reason_code_but_never_the_token(idp, ident, caplog):
    caplog.set_level("INFO", logger="homereach.identity")
    token = idp.mint(aud="someone-else")
    reject(ident, token)
    assert "audience" in caplog.text
    assert token not in caplog.text and token.split(".")[1] not in caplog.text


# ---- revocation ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("revoked", ["user-1", "tok-1", "sess-9"])
def test_revoked_subject_token_or_session_is_flagged(idp, ident, revoked):
    ident.revoked.add(revoked)
    assert ident.authenticate(bearer(idp.mint(sid="sess-9"))).session_revoked is True
    assert ident.authenticate(bearer(idp.mint(sub="someone-else", jti="x", sid="y"))).session_revoked is False


# ---- configuration ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("change", "message"), [
    ({"algorithms": ("HS256",)}, "algorithms"),
    ({"algorithms": ("none",)}, "algorithms"),
    ({"algorithms": ()}, "algorithms"),
    ({"role_map": {}}, "role map is empty"),
    ({"role_map": {"x": "superadmin"}}, "not a human role"),
    ({"role_map": {"": "coordinator"}}, "empty identity-provider value"),
    ({"leeway_seconds": 900}, "leeway"),
    ({"max_token_lifetime_seconds": 5}, "lifetime"),
    ({"require_mfa": True, "mfa_amr": frozenset()}, "mfa amr"),
    ({"issuer": " "}, "issuer is required"),
])
def test_unusable_configuration_is_refused(change, message):
    base = {"issuer": "https://i", "audience": "a", "jwks_url": "https://i/j", "role_map": ROLE_MAP}
    with pytest.raises(ValueError, match=message):
        OidcConfig(**{**base, **change})


# ---- key rotation and the key cache ------------------------------------------------------------------------------------
def test_rotation_new_key_is_picked_up_after_the_refresh_interval(idp):
    clock = Clock()
    ident = make(idp, clock)
    ident.authenticate(bearer(idp.mint()))
    assert idp.counter == 1
    idp.add_key("key-2")
    clock.t += 5
    reject(ident, idp.mint(kid="key-2"))  # too soon to look again: refresh is rate limited
    assert idp.counter == 1
    clock.t += 30
    assert ident.authenticate(bearer(idp.mint(kid="key-2"))).subject == "user-1"
    assert idp.counter == 2


def test_retired_key_stops_working_after_the_next_refresh(idp):
    clock = Clock()
    ident = make(idp, clock)
    old = idp.mint()
    ident.authenticate(bearer(old))
    idp.add_key("key-2")
    idp.retire("key-1")
    clock.t += 700  # past the ttl: keys are reloaded
    reject(ident, old)
    assert ident.authenticate(bearer(idp.mint(kid="key-2"))).subject == "user-1"


def test_random_key_ids_cannot_make_us_hammer_the_provider(idp):
    clock = Clock()
    ident = make(idp, clock)
    ident.authenticate(bearer(idp.mint()))
    for i in range(200):
        reject(ident, idp.mint(kid=f"junk-{i}", private=rsa_key("attacker")))
    assert idp.counter <= 2  # one initial load, at most one extra attempt inside the interval
    clock.t += 31
    reject(ident, idp.mint(kid="junk-x", private=rsa_key("attacker")))
    assert idp.counter <= 3


def test_keys_are_reloaded_after_the_ttl(idp):
    clock = Clock()
    ident = make(idp, clock)
    ident.authenticate(bearer(idp.mint()))
    clock.t += 601
    ident.authenticate(bearer(idp.mint()))
    assert idp.counter == 2


def test_provider_outage_keeps_cached_keys_working_for_a_while_then_fails_closed(idp):
    clock = Clock()
    ident = make(idp, clock)
    ident.authenticate(bearer(idp.mint()))
    idp.fail = True
    clock.t += 700
    assert ident.authenticate(bearer(idp.mint())).subject == "user-1"  # stale keys, outage tolerated
    clock.t += 3000  # beyond max_stale (3600 since the last good load)
    reject(ident, idp.mint())
    idp.fail = False
    clock.t += 31
    assert ident.authenticate(bearer(idp.mint())).subject == "user-1"  # recovers on its own


def test_outage_at_first_use_fails_closed_and_recovers(idp):
    clock = Clock()
    idp.fail = True
    ident = make(idp, clock)
    reject(ident, idp.mint())
    reject(ident, idp.mint())
    assert idp.counter == 1  # not retried on every request
    idp.fail = False
    clock.t += 31
    assert ident.authenticate(bearer(idp.mint())).subject == "user-1"


def test_encryption_keys_and_keys_without_ids_are_ignored(idp):
    idp.extra_jwks = [
        {**idp.jwks()["keys"][0], "kid": "enc-1", "use": "enc"},
        {k: v for k, v in idp.jwks()["keys"][0].items() if k != "kid"},
    ]
    clock = Clock()
    ident = make(idp, clock)
    ident.authenticate(bearer(idp.mint()))
    reject(ident, idp.mint(kid="enc-1", private=rsa_key("key-1")))


# ---- fetching keys over HTTP ------------------------------------------------------------------------------------------
def test_fetch_reads_keys_from_the_provider(idp):
    with serve(idp) as base:
        keys = fetch_jwks(f"{base}/jwks.json", allow_http=True)
    assert [k["kid"] for k in keys["keys"]] == ["key-1"]


@pytest.mark.parametrize("url", ["http://idp.example.org/jwks.json", "file:///etc/passwd", "ftp://x/y", "https:///nohost", "//x/y"])
def test_fetch_refuses_insecure_or_odd_urls(url):
    with pytest.raises(ValueError):
        fetch_jwks(url)


def test_plain_http_is_only_for_local_development():
    with pytest.raises(ValueError, match="https"):
        fetch_jwks("http://127.0.0.1:1/jwks.json", allow_http=False)


@pytest.mark.parametrize(("path", "message"), [("/big", "too large"), ("/notjson", "Expecting value"), ("/nokeys", "no key list")])
def test_fetch_rejects_bad_responses(idp, path, message):
    with serve(idp) as base, pytest.raises(ValueError, match=message):
        fetch_jwks(base + path, allow_http=True)


def test_fetch_does_not_follow_redirects(idp):
    with serve(idp) as base, pytest.raises(urllib.error.HTTPError):
        fetch_jwks(base + "/redirect", allow_http=True)


# ---- through the real application -------------------------------------------------------------------------------------
def test_application_authenticates_with_oidc_tokens_end_to_end():
    idp = MockIdp(issuer="https://idp.example.test")  # real clock: the application uses the real time
    with serve(idp) as base:
        settings = Settings(
            env="dev", database_url="sqlite+pysqlite://", identity="oidc", oidc_issuer=idp.issuer, oidc_audience=idp.audience,
            oidc_jwks_url=f"{base}/jwks.json", oidc_role_map=json.dumps(ROLE_MAP))
        engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        client = TestClient(create_app(settings, engine=engine), raise_server_exceptions=False)

        def call(method, path, token=None, **kw):
            headers = {"authorization": f"Bearer {token}"} if token else {}
            return client.request(method, f"/api/v1{path}", headers=headers, **kw)

        coordinator = idp.mint(roles=["coordinators"])
        assert call("POST", "/workspace/initialize", json={}).status_code == 401  # no token
        assert call("POST", "/workspace/initialize", coordinator, json={}).status_code == 200
        listed = call("GET", "/referrals", coordinator)
        assert listed.status_code == 200 and len(listed.json()["items"]) >= 1

        no_roles = idp.mint(roles=["sales"])  # authenticated, but the role map grants nothing: deny by default
        assert call("GET", "/referrals", no_roles).status_code == 403

        bad = call("GET", "/referrals", idp.mint(aud="someone-else"))
        assert bad.status_code == 401 and bad.json()["error"]["code"] == "authentication_required"
        assert "audience" not in bad.text

        no_mfa = call("GET", "/referrals", idp.mint(amr=["pwd"]))
        assert no_mfa.status_code == 401

        other_tenant = idp.mint(tenant="t2", roles=["coordinators"])
        isolated = call("GET", "/referrals", other_tenant)
        assert isolated.status_code == 200 and isolated.json()["items"] == []  # tenant comes from the token, not the client

        metrics = client.app.state.metrics
        # initialize, the list, the unmapped role (a 403, not a rejection) and the other tenant
        assert metrics.identity_authentications.value(result="accepted") == 4
        assert metrics.identity_authentications.value(result="revoked") == 0
        assert metrics.identity_rejections.value(reason="audience") == 1
        assert metrics.identity_rejections.value(reason="mfa_required") == 1
        refused = idp.mint(aud="someone-else")
        assert refused not in metrics.registry.render()

        client.app.state.identity.revoked.add("user-1")
        assert call("GET", "/referrals", coordinator).status_code == 401
        assert metrics.identity_authentications.value(result="revoked") == 1
        assert metrics.identity_rejections.value(reason="audience") == 1  # an ended session is not a bad token


def test_a_rejection_reason_is_counted_and_an_unknown_one_collapses():
    assert rejection_reason("audience") == "audience"
    assert rejection_reason("not-a-real-reason") == "other"
    idp = MockIdp(now=1_800_000_000.0)
    ident = make(idp)
    seen: list[str] = []
    ident.on_rejection = seen.append
    token = idp.mint(aud="someone-else")
    reject(ident, token)
    assert seen == ["audience"] and token not in "".join(seen)
    ident.authenticate(bearer(idp.mint()))
    assert seen == ["audience"]  # a token that verifies is not a rejection


def test_the_development_token_is_not_counted_as_an_oidc_decision():
    engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    client = TestClient(create_app(Settings(env="dev", database_url="sqlite+pysqlite://"), engine=engine),
                        raise_server_exceptions=False)
    assert client.get("/api/v1/referrals", headers={"authorization": "Bearer nope"}).status_code == 401
    metrics = client.app.state.metrics
    assert metrics.identity_authentications.value(result="accepted") == 0
    assert metrics.identity_rejections.value(reason="malformed") == 0
