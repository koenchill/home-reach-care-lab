"""Back-channel logout (ID-1). The provider posts a logout token; every API instance then refuses that session.

Synthetic only. The logout token is a real signature from the mock provider, and two application instances share one database
so the test fails if revocation stays in one process's memory.
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from homereach.api.app import create_app
from homereach.api.oidc import LOGOUT_EVENT, Reject
from homereach.api.settings import Settings
from homereach.persistence.db import create_all, session_factory
from homereach.persistence.models import SessionRevocation
from homereach.persistence.revocation import blocks, record

from .mock_idp import MockIdp, serve
from .test_oidc import ROLE_MAP, make

CLIENT = "spa-client"
PATH = "/api/v1/oidc/backchannel-logout"
FORM = "application/x-www-form-urlencoded"


def mint_logout(idp: MockIdp, drop: tuple[str, ...] = (), **over):
    claims = {"aud": CLIENT, "ttl": 120, "jti": "logout-1", "events": {LOGOUT_EVENT: {}}, "sid": "sess-9"}
    claims.update(over)
    base_drop = ["tenant", "roles", "amr"]
    if claims.get("sub") is None:
        base_drop.append("sub")
    claims = {k: v for k, v in claims.items() if v is not None}
    return idp.mint(drop=(*base_drop, *drop), **claims)


def post_logout(client: TestClient, token: str):
    return client.post(PATH, content=urlencode({"logout_token": token}).encode(), headers={"content-type": FORM})


def authed(client: TestClient, method: str, path: str, token: str, **kw):
    headers = {"authorization": f"Bearer {token}"}
    return client.request(method, f"/api/v1{path}", headers=headers, **kw)


@contextmanager
def running(client_id: str = CLIENT):
    idp = MockIdp(now=time.time())
    engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with serve(idp) as base:
        def client(cid: str = client_id) -> TestClient:
            settings = Settings(
                env="dev", database_url="sqlite+pysqlite://", identity="oidc", oidc_issuer=idp.issuer,
                oidc_audience=idp.audience, oidc_jwks_url=f"{base}/jwks.json", oidc_role_map=json.dumps(ROLE_MAP),
                oidc_client_id=cid,
            )
            return TestClient(create_app(settings, engine=engine), raise_server_exceptions=False)

        yield idp, engine, client


def _stored(engine) -> list[tuple[str, str]]:
    with Session(engine) as s:
        rows = s.execute(select(SessionRevocation.kind, SessionRevocation.value)).all()
    return [(k, v) for k, v in rows]


# ---- the logout token itself, before it touches the database -------------------------------------------------------
def test_a_session_id_on_the_access_token_is_remembered():
    idp = MockIdp(now=1_800_000_000.0)
    assert make(idp).authenticate(f"Bearer {idp.mint(sid='sess-9')}").idp_sid == "sess-9"
    assert make(idp).authenticate(f"Bearer {idp.mint()}").idp_sid is None


def test_logout_notice_accepts_a_session_and_rejects_without_leaking_the_token():
    idp = MockIdp(now=1_800_000_000.0)
    ident = make(idp)
    notice = ident.logout_notice(mint_logout(idp), CLIENT)
    assert (notice.session_id, notice.subject, notice.jti) == ("sess-9", None, "logout-1")
    both = ident.logout_notice(mint_logout(idp, sub="user-1"), CLIENT)
    assert (both.session_id, both.subject) == ("sess-9", "user-1")
    subject_only = ident.logout_notice(mint_logout(idp, sid=None, sub="user-9"), CLIENT)
    assert subject_only.session_id is None and subject_only.subject == "user-9"

    token = mint_logout(idp, nonce="n-secret")
    with pytest.raises(Reject) as caught:
        ident.logout_notice(token, CLIENT)
    assert caught.value.reason == "nonce_not_allowed"
    assert token not in str(caught.value) and "n-secret" not in str(caught.value)


@pytest.mark.parametrize(("over", "reason"), [
    ({"aud": "someone-else"}, "audience"),
    ({"events": {LOGOUT_EVENT: {"extra": True}}}, "bad_events"),
    ({"events": {}}, "bad_events"),
    ({"sid": None}, "no_session"),
    ({"ttl": -120}, "expired"),
])
def test_logout_notice_rejects(over, reason):
    idp = MockIdp(now=1_800_000_000.0)
    with pytest.raises(Reject) as caught:
        make(idp).logout_notice(mint_logout(idp, **over), CLIENT)
    assert caught.value.reason == reason


def test_a_logout_token_signed_by_the_wrong_key_is_rejected():
    idp = MockIdp(now=1_800_000_000.0)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = mint_logout(idp, kid="no-such-key", private=other)
    with pytest.raises(Reject) as caught:
        make(idp).logout_notice(token, CLIENT)
    assert caught.value.reason == "unknown_kid"


# ---- the shared store ------------------------------------------------------------------------------------------------
def test_a_revocation_blocks_until_the_access_token_could_no_longer_be_alive_and_a_token_id_is_not_a_session():
    engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    create_all(engine)
    factory = session_factory(engine)
    now = datetime(2026, 10, 23, tzinfo=UTC)
    with factory() as s:
        assert record(
            s, jti="logout-1", jti_until=now + timedelta(minutes=2), kind="sid", value="sess-9",
            hold_until=now + timedelta(minutes=5), now=now,
        ) == "accepted"
        s.commit()
    with factory() as s:
        assert blocks(s, "user-1", "sess-9", now + timedelta(minutes=1))
        assert not blocks(s, "user-1", "sess-other", now + timedelta(minutes=1))
        assert not blocks(s, "logout-1", None, now + timedelta(minutes=1))  # the token id is not a subject
        assert not blocks(s, "user-1", "sess-9", now + timedelta(minutes=6))
        assert record(
            s, jti="logout-1", jti_until=now + timedelta(minutes=2), kind="sid", value="sess-9",
            hold_until=now + timedelta(minutes=5), now=now + timedelta(minutes=1),
        ) == "replay"
        s.commit()


def test_a_client_id_with_a_space_or_a_secret_is_refused_without_echoing_it():
    secret = "client secret value"
    with pytest.raises(RuntimeError, match="HOMEREACH_OIDC_CLIENT_ID") as caught:
        Settings(env="dev", oidc_client_id=secret).validate_for_production()
    assert secret not in str(caught.value)
    with pytest.raises(RuntimeError, match="HOMEREACH_OIDC_CLIENT_ID"):
        Settings(env="dev", oidc_client_id="a" * 201).validate_for_production()
    Settings(env="dev", oidc_client_id="a" * 200).validate_for_production()
    Settings(env="dev", oidc_client_id="").validate_for_production()


# ---- through the application, on two instances -----------------------------------------------------------------------
def test_a_logout_on_one_instance_ends_that_session_on_every_instance(caplog):
    caplog.set_level("INFO")
    with running() as (idp, engine, client):
        idp.now = time.time()
        here, there = client(), client()
        access = idp.mint(sid="sess-9", jti="tok-a", roles=["coordinators"])
        other_session = idp.mint(sid="sess-other", jti="tok-b", roles=["coordinators"])
        no_sid = idp.mint(jti="tok-c", roles=["coordinators"])
        someone_else = idp.mint(sub="user-2", sid="sess-2", jti="tok-d", roles=["coordinators"])
        assert authed(here, "POST", "/workspace/initialize", access, json={}).status_code == 200
        assert authed(there, "GET", "/referrals", access).status_code == 200

        as_json = here.post(PATH, json={"logout_token": "not-a-token"})
        assert as_json.status_code == 415 and "not-a-token" not in as_json.text
        other_route = here.post(
            "/api/v1/workspace/initialize", content=b"logout_token=abc", headers={"content-type": FORM},
        )
        assert other_route.status_code == 415
        assert authed(here, "GET", "/referrals", access).status_code == 200  # neither refusal ended the session

        logout = mint_logout(idp, sub="user-1")  # sid and sub: only the session is ended
        logged_out = post_logout(there, logout)  # the other instance receives it
        assert logged_out.status_code == 200 and logged_out.content == b""
        assert logout not in caplog.text and logout.split(".")[1] not in caplog.text
        assert ("sid", "sess-9") in _stored(engine)
        assert ("sub", "user-1") not in _stored(engine)
        assert all(logout not in value for _, value in _stored(engine))

        assert authed(here, "GET", "/referrals", access).status_code == 401
        assert here.app.state.metrics.identity_authentications.value(result="revoked") >= 1
        assert here.app.state.metrics.identity_rejections.value(reason="signature_or_format") == 0
        assert authed(there, "GET", "/referrals", access).status_code == 401
        # A different session for the same person, and a token that carries no session id, keep working.
        assert authed(here, "GET", "/referrals", other_session).status_code == 200
        assert authed(here, "GET", "/referrals", no_sid).status_code == 200
        assert authed(there, "GET", "/referrals", someone_else).status_code == 200

        again = post_logout(here, logout)
        assert again.status_code == 400 and logout not in again.text
        assert there.app.state.metrics.backchannel_logouts.value(result="accepted") == 1
        assert here.app.state.metrics.backchannel_logouts.value(result="rejected") == 1


def test_a_logout_that_names_only_the_subject_ends_every_session_for_that_person():
    with running() as (idp, engine, client):
        idp.now = time.time()
        app = client()
        first = idp.mint(sid="sess-1", jti="tok-1", roles=["coordinators"])
        second = idp.mint(sid="sess-2", jti="tok-2", roles=["coordinators"])
        no_sid = idp.mint(jti="tok-3", roles=["coordinators"])
        other = idp.mint(sub="user-2", sid="sess-9", jti="tok-4", roles=["coordinators"])
        assert authed(app, "POST", "/workspace/initialize", first, json={}).status_code == 200
        assert post_logout(app, mint_logout(idp, sid=None, sub="user-1", jti="logout-sub")).status_code == 200
        assert ("sub", "user-1") in _stored(engine)
        for token in (first, second, no_sid):
            assert authed(app, "GET", "/referrals", token).status_code == 401
        assert authed(app, "GET", "/referrals", other).status_code == 200


def test_a_bad_logout_token_is_rejected_and_the_session_keeps_working(caplog):
    caplog.set_level("INFO")
    with running() as (idp, _engine, client):
        idp.now = time.time()
        app = client()
        access = idp.mint(sid="sess-9", jti="tok-a", roles=["coordinators"])
        assert authed(app, "POST", "/workspace/initialize", access, json={}).status_code == 200
        token = mint_logout(idp)
        bad = token[:-4] + "aaaa"
        refused = post_logout(app, bad)
        assert refused.status_code == 400
        assert bad not in refused.text and bad not in caplog.text
        assert "signature_or_format" in caplog.text or "malformed" in caplog.text
        assert authed(app, "GET", "/referrals", access).status_code == 200
        assert _stored(app.app.state.engine) == []


def test_the_address_does_not_exist_until_a_client_id_is_configured():
    engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    dev = TestClient(create_app(Settings(env="dev", database_url="sqlite+pysqlite://"), engine=engine))
    assert post_logout(dev, "anything").status_code == 404
    oidc = Settings(
        env="dev", database_url="sqlite+pysqlite://", identity="oidc", oidc_issuer="https://idp.example.test",
        oidc_audience="homereach-api", oidc_jwks_url="https://idp.example.test/jwks.json",
        oidc_role_map=json.dumps(ROLE_MAP), oidc_client_id="",
    )
    unset = TestClient(create_app(oidc, engine=engine), raise_server_exceptions=False)
    assert post_logout(unset, "anything").status_code == 404
    assert unset.app.state.metrics.backchannel_logouts.value(result="rejected") == 0
