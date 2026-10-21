# ADR-0004: OIDC identity

Status: accepted for the synthetic prototype. Built and tested against a **mock** identity provider only. Real identity provider,
tenant claim contract, group names and MFA policy are human gate **H2.1**, so nothing here is approved for real users.

## Decision

1. **The identity provider authenticates; this service validates.** The provider owns passwords, MFA and conditional access. The
   API accepts a bearer token only if it can prove the token came from the configured issuer, for this audience, and is still
   valid. `HOMEREACH_IDENTITY=oidc` selects it. The local HS256 token port stays for development and is **refused in production**.
2. **Use a maintained JWT library, not our own parser.** Signature checking uses PyJWT with `cryptography`. We add the policy
   around it: only asymmetric algorithms from an allow-list (never `none`, never `HS*`, so the "sign with the public key as the
   secret" attack cannot work), required claims (`exp`, `iat`, `sub`, `iss`, `aud`), and our own time checks so they are testable.
3. **Time.** A 60 second leeway (configurable, at most 300), and a cap on `exp - iat` (default one hour). The cap bounds how long
   a session that was revoked at the provider can keep working, because we do not call the provider on each request.
4. **Keys come from the provider's JWKS, over HTTPS, with limits.** No redirects, 3 second timeout, 256 KB cap. The cache refreshes
   after a TTL and when it meets an unknown `kid`, but at most once per 30 seconds, so a flood of random key ids costs one fetch
   per interval. If the provider is down, cached keys keep working for up to 24 hours and then verification fails closed.
5. **MFA is required and checked.** The token's `amr` must contain a configured value (default `mfa`). Production refuses to start
   with this switched off. We trust the provider's statement; the conditional-access policy itself lives at the provider.
6. **Tenant and roles come from claims, never from the client.** The tenant claim must match a strict pattern. Roles go through
   an explicit map (`HOMEREACH_OIDC_ROLE_MAP`) from the provider's group names to internal human roles. A group that is not in
   the map grants nothing, an empty map is a startup error, and the map cannot target `system`: machine identities use signed job
   claims, never the identity provider.
7. **One generic failure.** Every rejected token produces the same `401 invalid or expired credentials`. The reason code
   (audience, issuer, expired, mfa_required, ...) is logged server-side; tokens and claims are never logged.
8. **Fail at startup, not at first login.** Settings validation builds the OIDC configuration and reports problems by name,
   never echoing values. Production also requires https issuer and JWKS URL.

## Not done (tracked in `roadmap.md`)

- **Real provider and sign-in flow.** The browser still has no login screen. The UI needs authorization code with PKCE, and
  tokens held in memory only (shared-device rule). This needs the provider (H2.1) and a UI task.
- **Discovery.** We take an explicit JWKS URL instead of reading `/.well-known/openid-configuration`. Simple and auditable; discovery
  can come later.
- **Revocation.** Revocation is a set held in memory per instance (as for the dev port), bounded by the token lifetime cap. Real
  revocation needs a shared store and the provider's back-channel logout (ID-4).
- **Token type.** We accept the provider's JWT access or ID token as configured by audience. Whether to require a specific `typ`
  or `azp` depends on how the provider is set up.
- **Operator-facing identity events.** Sign-in and rejection counters for monitoring (OPS-5).

## Consequences

- `PyJWT[crypto]` (and `cryptography`) join the runtime dependencies and the container image.
- Production configuration grows by a handful of variables, documented in `docs/configuration.md` and checked by a test.
- The mock provider in `backend/tests/mock_idp.py` is the contract test for any real provider: if a real provider's tokens do
  not pass the same cases, adjust the configuration, not the checks.
