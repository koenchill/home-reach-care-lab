"""Read an identity provider's published discovery document and say what this application needs from it (H2.1, ID-1).

    python scripts/check_oidc_provider.py https://login.example.org/tenant-1/v2.0
    python scripts/check_oidc_provider.py https://login.example.org/tenant-1/v2.0 --json

Operator tool only: the application itself takes explicit URLs and does not use discovery (adr/0004-oidc-identity.md).
Standard library only, so it runs on any machine. It sends one GET and nothing else: no credentials, no tokens, no client id.

What it can tell you is what the provider ADVERTISES. It cannot tell you what the provider is CONFIGURED to do for your client:
whether refresh tokens are issued and rotated for this client, which `amr` value means MFA, what the tenant and group claims are
called, whether the token endpoint allows this origin by CORS, or whether the redirect address is registered. Only a real sign-in
and a real renewal in staging show those (docs/runbooks/staging-signin-drill.md).

Exit status: 0 nothing that blocks this application, 1 something it cannot work with, 2 the document could not be read.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

MAX_BYTES = 256 * 1024
TIMEOUT_SECONDS = 5.0
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
# Mirrors HOMEREACH_OIDC_ALGORITHMS: only asymmetric signatures (adr/0004 point 2).
ASYMMETRIC_PREFIXES = ("RS", "PS", "ES")


class CheckError(Exception):
    """The document could not be fetched or understood. The message is safe to print (no body, no headers)."""


@dataclass(frozen=True)
class Finding:
    level: str  # ok | warn | fail | info
    key: str
    text: str


def allowed_url(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return True
    return parts.scheme == "http" and (parts.hostname or "") in LOCAL_HOSTS


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None


def discovery_url(issuer: str) -> str:
    return issuer.rstrip("/") + "/.well-known/openid-configuration"


def fetch_json(url: str, timeout: float = TIMEOUT_SECONDS, max_bytes: int = MAX_BYTES) -> dict:
    """GET one JSON object: https (or http for localhost), no redirects, a time limit and a size limit."""
    if not allowed_url(url):
        raise CheckError("the address must be https (http is accepted only for localhost)")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(urllib.request.Request(url, headers={"accept": "application/json"}), timeout=timeout) as r:
            raw = r.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            raise CheckError("the provider redirected; redirects are not followed (use the final address as the issuer)") from None
        raise CheckError(f"the provider answered HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise CheckError("could not reach the provider (network error, TLS error or timeout)") from None
    if len(raw) > max_bytes:
        raise CheckError(f"the document is larger than {max_bytes // 1024} KB")
    try:
        doc = json.loads(raw)
    except ValueError:
        raise CheckError("the document is not JSON") from None
    if not isinstance(doc, dict):
        raise CheckError("the document is not a JSON object")
    return doc


def _list(doc: dict, key: str) -> list[str] | None:
    value = doc.get(key)
    if value is None:
        return None
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str)]


def evaluate(doc: dict, issuer: str) -> list[Finding]:
    """Compare a discovery document with what the API and the browser sign-in need. Pure, so it is tested without a network."""
    out: list[Finding] = []

    def add(level: str, key: str, text: str) -> None:
        out.append(Finding(level, key, text))

    # The token's `iss` must equal HOMEREACH_OIDC_ISSUER exactly; the document says what the provider puts there.
    declared = doc.get("issuer")
    if not isinstance(declared, str) or not declared:
        add("fail", "issuer", "the document names no issuer")
    elif declared != issuer:
        add("fail", "issuer", f"the document's issuer is {declared!r}, not the address you gave; HOMEREACH_OIDC_ISSUER must equal what tokens carry")
    else:
        add("ok", "issuer", "the document's issuer equals the address you gave")

    for key, why in (
        ("authorization_endpoint", "VITE_OIDC_AUTHORIZE_URL"),
        ("token_endpoint", "VITE_OIDC_TOKEN_URL"),
        ("jwks_uri", "HOMEREACH_OIDC_JWKS_URL"),
    ):
        value = doc.get(key)
        if not isinstance(value, str) or not value:
            add("fail", key, f"not published (needed for {why})")
        elif not allowed_url(value):
            add("fail", key, f"{value} is not https (needed for {why})")
        else:
            add("ok", key, f"{value} (for {why})")

    methods = _list(doc, "code_challenge_methods_supported")
    if methods is None:
        add("warn", "pkce", "PKCE support is not advertised; the browser sign-in always sends S256, so confirm the provider accepts it")
    elif "S256" not in methods:
        add("fail", "pkce", "S256 is not among the supported code challenge methods; the browser sign-in cannot work without it")
    else:
        add("ok", "pkce", "S256 supported")

    grants = _list(doc, "grant_types_supported")
    if grants is None:
        add("info", "grants", "supported grant types are not advertised (the OpenID default is authorization_code and implicit)")
    else:
        if "authorization_code" not in grants:
            add("fail", "grant:authorization_code", "authorization_code is not supported; the browser sign-in cannot work")
        else:
            add("ok", "grant:authorization_code", "authorization_code supported")
        if "refresh_token" not in grants:
            add("warn", "grant:refresh_token", "refresh_token is not supported: no quiet renewal, a session ends with the access token (the warning strip covers this)")
        else:
            add("ok", "grant:refresh_token", "refresh_token supported (whether it is issued and rotated for your client is a provider setting this cannot see)")

    scopes = _list(doc, "scopes_supported")
    if scopes is None:
        add("info", "scope", "supported scopes are not advertised; most providers need offline_access in VITE_OIDC_SCOPE to issue a refresh token")
    elif "openid" not in scopes:
        add("fail", "scope", "openid is not a supported scope")
    elif "offline_access" in scopes:
        add("ok", "scope", "offline_access is available: set VITE_OIDC_SCOPE to include it for quiet renewal")
    else:
        add("warn", "scope", "offline_access is not listed; this provider may use another way to issue refresh tokens, or none")

    algs = _list(doc, "id_token_signing_alg_values_supported")
    if algs is None:
        add("info", "algorithms", "signing algorithms are not advertised; the API accepts only RS*, PS* and ES* (HOMEREACH_OIDC_ALGORITHMS)")
    else:
        usable = [a for a in algs if a.startswith(ASYMMETRIC_PREFIXES)]
        if not usable:
            add("fail", "algorithms", f"no asymmetric signing algorithm offered ({', '.join(algs) or 'none listed'}); the API refuses HS* and none")
        else:
            add("ok", "algorithms", f"asymmetric algorithms offered: {', '.join(usable)} (set HOMEREACH_OIDC_ALGORITHMS to the ones your tokens use)")

    auth_methods = _list(doc, "token_endpoint_auth_methods_supported")
    if auth_methods is not None and "none" not in auth_methods:
        add("warn", "public_client", "'none' is not listed for the token endpoint; the browser is a public client with no secret, so this provider may refuse it")

    revocation = doc.get("revocation_endpoint")
    if isinstance(revocation, str) and revocation and allowed_url(revocation):
        add("ok", "revocation", f"{revocation} (for VITE_OIDC_REVOCATION_URL; sign-out posts the refresh token there)")
    elif isinstance(revocation, str) and revocation:
        add("warn", "revocation", "a revocation endpoint is published but it is not https")
    else:
        add("info", "revocation", "no revocation endpoint is published; sign-out drops the refresh token locally and does not revoke it at the provider")

    end_session = doc.get("end_session_endpoint")
    if isinstance(end_session, str) and end_session:
        add("info", "logout", f"{end_session} (for VITE_OIDC_LOGOUT_URL)")
    else:
        add("info", "logout", "no end-session endpoint is published; sign-out will not end the provider's own session")

    backchannel = doc.get("backchannel_logout_supported")
    if backchannel is True:
        by_session = doc.get("backchannel_logout_session_supported") is True
        how = "it names a session (sid)" if by_session else "it names the subject, so every session for that person ends"
        add("ok", "backchannel", "back-channel logout is supported and " + how
            + "; register POST /api/v1/oidc/backchannel-logout and set HOMEREACH_OIDC_CLIENT_ID")
    elif backchannel is False:
        add("warn", "backchannel",
            "back-channel logout is not supported; a session ended at the provider keeps working here until the access token expires")
    else:
        add("info", "backchannel", "back-channel logout is not advertised")

    return out


def suggested_settings(doc: dict) -> dict[str, str]:
    """Candidate values to paste into the configuration. They are suggestions to review, not a configuration to trust."""
    out: dict[str, str] = {}
    for env, key in (
        ("HOMEREACH_OIDC_ISSUER", "issuer"),
        ("HOMEREACH_OIDC_JWKS_URL", "jwks_uri"),
        ("VITE_OIDC_AUTHORIZE_URL", "authorization_endpoint"),
        ("VITE_OIDC_TOKEN_URL", "token_endpoint"),
        ("VITE_OIDC_LOGOUT_URL", "end_session_endpoint"),
        ("VITE_OIDC_REVOCATION_URL", "revocation_endpoint"),
    ):
        v = doc.get(key)
        if isinstance(v, str) and v and allowed_url(v):
            out[env] = v
    return out


NOT_CHECKED = (
    "which `amr` value means multi-factor (HOMEREACH_OIDC_MFA_AMR)",
    "the claim names for tenant and groups, and the group names for HOMEREACH_OIDC_ROLE_MAP",
    "whether this client is issued and rotated refresh tokens",
    "CORS on the token endpoint for the application's origin",
    "the redirect address registered for the client, and PKCE required for it",
    "the audience (HOMEREACH_OIDC_AUDIENCE, VITE_OIDC_AUDIENCE)",
    "the lifetime of tokens (the API rejects exp - iat above HOMEREACH_OIDC_MAX_TOKEN_LIFETIME_SECONDS)",
    "whether the access token carries sid (a back-channel logout of one session cannot reach a token that does not)",
)

MARKS = {"ok": "[ok]  ", "warn": "[warn]", "fail": "[FAIL]", "info": "[info]"}


def render(findings: list[Finding], settings: dict[str, str]) -> str:
    lines = [f"{MARKS[f.level]} {f.text}" for f in findings]
    if settings:
        lines += ["", "Candidate settings (review before use):"] + [f"  {k}={v}" for k, v in settings.items()]
    lines += ["", "Not checkable from the discovery document; only a real sign-in and renewal show these:"] + [f"  - {n}" for n in NOT_CHECKED]
    return "\n".join(lines)


def main(argv: list[str] | None = None, fetch=fetch_json, out=None) -> int:  # noqa: ANN001
    out = out or sys.stdout
    p = argparse.ArgumentParser(description="Check an identity provider's discovery document against what this application needs.")
    p.add_argument("issuer", help="the issuer address, exactly as tokens carry it in `iss`")
    p.add_argument("--json", action="store_true", help="print findings as JSON")
    args = p.parse_args(argv)
    try:
        doc = fetch(discovery_url(args.issuer))
    except CheckError as exc:
        print(f"could not read the discovery document: {exc}", file=out)
        return 2
    findings = evaluate(doc, args.issuer)
    settings = suggested_settings(doc)
    if args.json:
        print(json.dumps({"findings": [asdict(f) for f in findings], "settings": settings, "not_checked": list(NOT_CHECKED)}, indent=2), file=out)
    else:
        print(render(findings, settings), file=out)
    return 1 if any(f.level == "fail" for f in findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
