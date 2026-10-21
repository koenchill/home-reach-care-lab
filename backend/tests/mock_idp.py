"""A mock OIDC identity provider for tests (ID-1): real RSA/EC keys, a real JWKS document, tokens with controllable claims,
and an optional tiny HTTP server so the production fetch path (`fetch_jwks`) is exercised too. Synthetic only."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

_RSA_CACHE: dict[str, Any] = {}


def rsa_key(name: str):
    """RSA key generation is slow; generate each named key once per test session."""
    if name not in _RSA_CACHE:
        _RSA_CACHE[name] = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return _RSA_CACHE[name]


class MockIdp:
    def __init__(self, issuer: str = "https://idp.example.test", audience: str = "homereach-api", now: float | None = None) -> None:
        self.issuer, self.audience = issuer, audience
        self.now = time.time() if now is None else now
        self.keys: dict[str, tuple[Any, str]] = {}  # kid -> (private key, alg)
        self.extra_jwks: list[dict] = []  # raw entries appended to the published set (for odd-key tests)
        self.counter = 0
        self.fail = False
        self.add_key("key-1")

    # -- keys
    def add_key(self, kid: str, alg: str = "RS256", private=None) -> None:
        if private is None:
            private = ec.generate_private_key(ec.SECP256R1()) if alg.startswith("ES") else rsa_key(kid)
        self.keys[kid] = (private, alg)

    def retire(self, kid: str) -> None:
        self.keys.pop(kid, None)

    def jwks(self) -> dict:
        out = []
        for kid, (priv, alg) in self.keys.items():
            algo = ECAlgorithm if alg.startswith("ES") else RSAAlgorithm
            jwk = json.loads(algo.to_jwk(priv.public_key()))
            out.append({**jwk, "kid": kid, "use": "sig", "alg": alg})
        return {"keys": [*out, *self.extra_jwks]}

    def fetch(self) -> dict:
        """What the JwksCache calls instead of the network; counts calls and can simulate an outage."""
        self.counter += 1
        if self.fail:
            raise OSError("idp unreachable")
        return self.jwks()

    # -- tokens
    def claims(self, **over: Any) -> dict[str, Any]:
        iat = self.now + over.pop("iat_offset", 0)
        base: dict[str, Any] = {
            "iss": self.issuer, "aud": self.audience, "sub": "user-1", "iat": iat, "exp": iat + over.pop("ttl", 900),
            "jti": "tok-1", "tenant": "t1", "roles": ["coordinators"], "amr": ["pwd", "mfa"],
        }
        base.update(over)
        return base

    def mint(self, *, kid: str = "key-1", drop: tuple[str, ...] = (), private=None, alg: str | None = None, **over: Any) -> str:
        claims = {k: v for k, v in self.claims(**over).items() if k not in drop}
        priv, key_alg = self.keys[kid] if kid in self.keys else (private, alg or "RS256")
        return jwt.encode(claims, private if private is not None else priv, algorithm=alg or key_alg, headers={"kid": kid})


# ---- HTTP -----------------------------------------------------------------------------------------------------------
@contextmanager
def serve(idp: MockIdp) -> Iterator[str]:
    """Serve the mock provider on 127.0.0.1 and yield the base URL. /jwks.json, plus misbehaving endpoints for fetch tests."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:  # silence
            pass

        def _send(self, status: int, body: bytes, ctype: str = "application/json", headers: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            idp.counter += 1
            if self.path == "/jwks.json":
                if idp.fail:
                    return self._send(503, b"{}")
                return self._send(200, json.dumps(idp.jwks()).encode())
            if self.path == "/redirect":
                return self._send(302, b"", headers={"Location": "/jwks.json"})
            if self.path == "/big":
                return self._send(200, b'{"keys": [], "pad": "' + b"x" * (300 * 1024) + b'"}')
            if self.path == "/notjson":
                return self._send(200, b"<html>not json</html>", "text/html")
            if self.path == "/nokeys":
                return self._send(200, b'{"hello": "world"}')
            return self._send(404, b"{}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
