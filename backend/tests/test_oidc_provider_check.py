"""The provider check (H2.1 preparation): what it concludes from a discovery document, and how it fetches one.
The script lives in scripts/ (standard library only); it is loaded here by path. Nothing here contacts a real provider."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("check_oidc_provider", Path(__file__).resolve().parents[2] / "scripts" / "check_oidc_provider.py")
assert _spec and _spec.loader
cp = importlib.util.module_from_spec(_spec)
sys.modules["check_oidc_provider"] = cp
_spec.loader.exec_module(cp)

ISSUER = "https://login.example.org/t1/v2.0"


def good(**over) -> dict:
    doc = {
        "issuer": ISSUER,
        "authorization_endpoint": "https://login.example.org/t1/authorize",
        "token_endpoint": "https://login.example.org/t1/token",
        "jwks_uri": "https://login.example.org/t1/keys",
        "end_session_endpoint": "https://login.example.org/t1/logout",
        "code_challenge_methods_supported": ["S256"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "scopes_supported": ["openid", "profile", "offline_access"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
    }
    doc.update(over)
    return {k: v for k, v in doc.items() if v is not None}


def levels(findings) -> dict[str, str]:
    return {f.key: f.level for f in findings}


def test_a_complete_document_has_nothing_that_blocks():
    f = cp.evaluate(good(), ISSUER)
    assert not [x for x in f if x.level in ("fail", "warn")]
    assert levels(f)["grant:refresh_token"] == "ok"


def test_a_different_issuer_is_a_failure_because_tokens_carry_the_documents_issuer():
    f = cp.evaluate(good(issuer=ISSUER + "/"), ISSUER)  # a trailing slash is a different string
    assert levels(f)["issuer"] == "fail"
    assert levels(cp.evaluate(good(issuer=None), ISSUER))["issuer"] == "fail"


@pytest.mark.parametrize("key", ["authorization_endpoint", "token_endpoint", "jwks_uri"])
def test_missing_or_insecure_endpoints_fail(key):
    assert levels(cp.evaluate(good(**{key: None}), ISSUER))[key] == "fail"
    assert levels(cp.evaluate(good(**{key: "http://login.example.org/x"}), ISSUER))[key] == "fail"


def test_pkce_without_s256_fails_and_unadvertised_pkce_only_warns():
    assert levels(cp.evaluate(good(code_challenge_methods_supported=["plain"]), ISSUER))["pkce"] == "fail"
    assert levels(cp.evaluate(good(code_challenge_methods_supported=None), ISSUER))["pkce"] == "warn"


def test_no_authorization_code_grant_fails_but_no_refresh_grant_only_warns():
    f = levels(cp.evaluate(good(grant_types_supported=["implicit"]), ISSUER))
    assert f["grant:authorization_code"] == "fail"
    assert f["grant:refresh_token"] == "warn"
    f = levels(cp.evaluate(good(grant_types_supported=["authorization_code"]), ISSUER))
    assert "grant:authorization_code" in f and f["grant:refresh_token"] == "warn"


def test_scope_findings():
    assert levels(cp.evaluate(good(scopes_supported=["profile"]), ISSUER))["scope"] == "fail"
    assert levels(cp.evaluate(good(scopes_supported=["openid"]), ISSUER))["scope"] == "warn"
    assert levels(cp.evaluate(good(scopes_supported=None), ISSUER))["scope"] == "info"


def test_symmetric_or_unsigned_algorithms_do_not_count():
    assert levels(cp.evaluate(good(id_token_signing_alg_values_supported=["HS256", "none"]), ISSUER))["algorithms"] == "fail"
    assert levels(cp.evaluate(good(id_token_signing_alg_values_supported=["HS256", "ES256"]), ISSUER))["algorithms"] == "ok"
    assert levels(cp.evaluate(good(id_token_signing_alg_values_supported=None), ISSUER))["algorithms"] == "info"


def test_a_provider_that_will_not_serve_a_public_client_is_warned_about():
    assert levels(cp.evaluate(good(token_endpoint_auth_methods_supported=["client_secret_basic"]), ISSUER))["public_client"] == "warn"
    assert "public_client" not in levels(cp.evaluate(good(token_endpoint_auth_methods_supported=None), ISSUER))


def test_malformed_values_do_not_crash_the_check():
    weird = good(grant_types_supported="refresh_token", scopes_supported={"a": 1}, code_challenge_methods_supported=7, issuer=5)
    f = cp.evaluate(weird, ISSUER)
    assert levels(f)["issuer"] == "fail" and levels(f)["pkce"] == "fail" and levels(f)["grant:authorization_code"] == "fail"


def test_suggested_settings_name_only_what_the_document_publishes():
    s = cp.suggested_settings(good(end_session_endpoint=None))
    assert s["HOMEREACH_OIDC_ISSUER"] == ISSUER
    assert s["VITE_OIDC_TOKEN_URL"].endswith("/token")
    assert "VITE_OIDC_LOGOUT_URL" not in s
    assert "VITE_OIDC_REVOCATION_URL" not in s
    published = cp.suggested_settings(good(revocation_endpoint="https://login.example.org/t1/revoke"))
    assert published["VITE_OIDC_REVOCATION_URL"].endswith("/revoke")
    assert levels(cp.evaluate(good(revocation_endpoint="https://login.example.org/t1/revoke"), ISSUER))["revocation"] == "ok"


def test_backchannel_support_is_reported_and_not_treated_as_a_url_to_copy():
    assert levels(cp.evaluate(good(), ISSUER))["backchannel"] == "info"
    warned = cp.evaluate(good(backchannel_logout_supported=False), ISSUER)
    assert levels(warned)["backchannel"] == "warn"
    ok = cp.evaluate(good(backchannel_logout_supported=True, backchannel_logout_session_supported=True), ISSUER)
    assert levels(ok)["backchannel"] == "ok"
    text = next(f.text for f in ok if f.key == "backchannel")
    assert "sid" in text and "HOMEREACH_OIDC_CLIENT_ID" in text
    assert "HOMEREACH_OIDC_CLIENT_ID" not in cp.suggested_settings(good(backchannel_logout_supported=True))


def test_the_report_always_lists_what_it_cannot_check():
    text = cp.render(cp.evaluate(good(), ISSUER), cp.suggested_settings(good()))
    assert "Not checkable" in text
    assert "refresh tokens" in text and "CORS" in text and "multi-factor" in text


def test_discovery_address_handles_a_trailing_slash():
    assert cp.discovery_url(ISSUER) == cp.discovery_url(ISSUER + "/") == ISSUER + "/.well-known/openid-configuration"


def test_only_https_or_localhost_http_is_fetched():
    assert cp.allowed_url("https://a.example/x")
    assert cp.allowed_url("http://localhost:8080/x") and cp.allowed_url("http://127.0.0.1/x")
    assert not cp.allowed_url("http://a.example/x") and not cp.allowed_url("ftp://a.example") and not cp.allowed_url("https:///x")
    with pytest.raises(cp.CheckError):
        cp.fetch_json("http://a.example/x")


# ---- fetching, against a real local server ---------------------------------------------------------------------------
class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        path = self.path
        if path.endswith("/ok/.well-known/openid-configuration"):
            body, code, headers = json.dumps({"issuer": "x"}).encode(), 200, {}
        elif "/redirect/" in path:
            body, code, headers = b"", 302, {"location": "http://127.0.0.1:1/elsewhere"}
        elif "/big/" in path:
            body, code, headers = b'{"a":"' + b"x" * 5000 + b'"}', 200, {}
        elif "/text/" in path:
            body, code, headers = b"<html>", 200, {}
        elif "/array/" in path:
            body, code, headers = b"[1]", 200, {}
        else:
            body, code, headers = b"no", 404, {}
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # noqa: ANN002
        pass


@pytest.fixture()
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_fetch_reads_a_json_object(server):
    assert cp.fetch_json(server + "/ok/.well-known/openid-configuration") == {"issuer": "x"}


@pytest.mark.parametrize(
    ("segment", "fragment"),
    [("redirect", "redirected"), ("text", "not JSON"), ("array", "not a JSON object"), ("missing", "HTTP 404")],
)
def test_fetch_refuses_redirects_and_non_objects_and_names_the_problem(server, segment, fragment):
    with pytest.raises(cp.CheckError, match=fragment):
        cp.fetch_json(f"{server}/{segment}/.well-known/openid-configuration")


def test_fetch_enforces_a_size_limit(server):
    with pytest.raises(cp.CheckError, match="larger than"):
        cp.fetch_json(f"{server}/big/x", max_bytes=1024)


def test_an_unreachable_provider_is_a_clean_error_without_details():
    with pytest.raises(cp.CheckError) as e:
        cp.fetch_json("http://127.0.0.1:1/x", timeout=1.0)
    assert "could not reach" in str(e.value)


# ---- the command -------------------------------------------------------------------------------------------------------
def run(doc_or_error, *extra):
    def fetch(url):
        if isinstance(doc_or_error, Exception):
            raise doc_or_error
        return doc_or_error

    buf = io.StringIO()
    code = cp.main([ISSUER, *extra], fetch=fetch, out=buf)
    return code, buf.getvalue()


def test_exit_status_is_zero_for_a_usable_provider_and_one_for_a_blocking_gap():
    assert run(good())[0] == 0
    assert run(good(code_challenge_methods_supported=["plain"]))[0] == 1
    assert run(good(grant_types_supported=["authorization_code"]))[0] == 0  # no refresh is a warning, not a blocker


def test_an_unreadable_document_is_status_two_and_prints_no_body():
    code, text = run(cp.CheckError("the document is not JSON"))
    assert code == 2 and "not JSON" in text


def test_json_output_is_parseable_and_carries_the_limits():
    code, text = run(good(), "--json")
    data = json.loads(text)
    assert code == 0 and data["settings"]["HOMEREACH_OIDC_ISSUER"] == ISSUER and data["not_checked"]
