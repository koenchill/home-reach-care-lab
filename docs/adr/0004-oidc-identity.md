# ADR-0004: OIDC identity

Status: accepted for the synthetic prototype. Built and tested against a **mock** identity provider only. The production provider
is Microsoft Entra ID (`../governance/owner-decisions.md`). No tenant is connected, so local sign-in stays the mock and the
development token. Connecting it is human gate **H2.1**. Nothing here is approved for real users.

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

## Production provider (decided 2026-10-23)

Microsoft Entra ID. Issuer `https://login.microsoftonline.com/{tenant-id}/v2.0`. Signing keys
`https://login.microsoftonline.com/{tenant-id}/discovery/v2.0/keys`. App role values are the internal role names
(`domain/roles.py`, `standard_oidc_role_map`), set in `HOMEREACH_OIDC_ROLE_MAP`; the default stays empty so a forgotten map fails
at startup. The access token must carry `amr` containing `mfa` (already required) and the deployment must request `offline_access`
so quiet renewal has a refresh token. **No tenant id exists, and this paper does not point the running service at Microsoft.**

## Not done (tracked in `roadmap.md`)

- **A connected provider.** The browser sign-in flow is built (below) and tested against a fake token endpoint. Creating the Entra
  tenant, the app roles, and one real sign-in in staging need H2.1. The agreement is not signed (`../governance/subprocessors.md`).
- **Discovery.** We take an explicit JWKS URL instead of reading `/.well-known/openid-configuration`. Simple and auditable; discovery
  can come later.
- **A live back-channel logout.** The endpoint and the shared store are built and tested against a mock provider (below). Registering
  `POST /api/v1/oidc/backchannel-logout` at Entra and confirming one real logout token need H2.1. The development token's revocation
  set stays in memory on one instance.
- **Token type.** We accept the provider's JWT access or ID token as configured by audience. Whether to require a specific `typ`
  or `azp` depends on how the provider is set up.

## Browser sign-in (addendum)

- **Authorization code with PKCE (S256), public client.** `frontend/src/auth/{pkce,oidc}.ts`. Explicit authorize and token URLs, no
  discovery, matching the API's explicit JWKS URL. Plain `http` is accepted only for localhost.
- **Token in memory only.** The access token lives in the session provider and is dropped on sign-out, when the API answers 401,
  and when its own lifetime ends (a timer from `expires_in`). *Amended: see "Quiet renewal" below.* Without a refresh token a session
  lasts at most one token lifetime and then sends the person back to the provider (which may sign them in again without a prompt).
- **One credential-free exception to the no-storage rule.** A full-page redirect loses memory, so the PKCE verifier, `state`,
  `nonce` and return path are kept in `sessionStorage` for the round trip, in one file (`auth/pending.ts`) that a narrow lint exception
  allows. The record is single-use (removed first thing on return, win or lose), expires after ten minutes, and nothing else may use
  browser storage. Alternatives were a pop-up (blocked on tablets and broken by providers that sever `window.opener`) or no PKCE
  (not acceptable for a public client).
- **Checks on return.** The `code` and `state` are taken out of the address bar and history immediately; `state` is compared; the
  code is exchanged once (guarded against React's double effect); the token response must be a bearer token; if an id token is
  returned its `nonce` must match (read for that and dropped; its signature is not verified in the browser because the API validates
  the token that is actually used). Provider error text is never shown.
- **Sign-in not offered by accident.** A production build with no settings shows "not set up", not a token box. The paste-a-token box
  exists only in development builds.
- **Quiet renewal (decided by the repository owner, 22 October 2026).** If the provider issues a refresh token (at most providers
  that means adding `offline_access` to `VITE_OIDC_SCOPE`), the session provider keeps it **in memory only**, in a private field next
  to the access token: never in storage, a URL, a log or an error message. A minute before the access token ends (or halfway through a
  token shorter than two minutes) it asks the token endpoint for a new one with `grant_type=refresh_token` and the client id (a public
  client: no secret exists in the browser), and takes the provider's replacement refresh token when one is sent (rotation, which we
  expect the provider to enforce; if it does not rotate the same token is reused). Rules: a refusal (400, 401, 403) is final, so
  renewal stops, the person is warned and the session ends with the current token; a network failure, 429 or server error is retried
  every 15 seconds until the token ends; an answer that arrives after sign-out is ignored; sign-out, a 401 from the API and token expiry
  all drop the refresh token. **A cap**: renewal never continues past `VITE_OIDC_MAX_SESSION_MINUTES` (default 480, from 5 to 1440)
  after the interactive sign-in, so a device left open does not stay signed in for ever. Suspension still takes effect on the next
  request, because the API checks it on every request whatever the token. What this costs: while the page is open, a script running
  in it (cross-site scripting) could read the refresh token and use it elsewhere until it is rotated or revoked, which a lone access
  token would not allow. Mitigations are rotation at the provider, the cap, the lint rule against browser storage, and a Content-Security-Policy on the
  built page (`configuration.md`): scripts and connections stay on this origin, plus the token and revocation origins named at
  build time. The development server does not apply it. `frame-ancestors` cannot be set from the page, so that part is still the
  host (OPS-8). The built page also disables camera, microphone and location, the same `Permissions-Policy` the API sends.
  **Sign-out revokes the refresh token when
  `VITE_OIDC_REVOCATION_URL` is set** (RFC 7009, public client, 3 second limit; a failure still signs the person out). With it unset, the
  token is only dropped locally. The provider's logout address ends its session where it supports that. Entra ID publishes the revocation
  address in its discovery document (`scripts/check_oidc_provider.py` copies it into the candidate settings).
- **Limits.** The provider's own session on a shared device outlives ours unless `VITE_OIDC_LOGOUT_URL` is set and the provider
  supports it. When renewal is not happening (no refresh token issued, refused, or the cap reached), a strip on every page warns from
  five minutes before the token ends (and in the last minute as an alert), says how many unsent offline events will be lost, and offers
  "Sign in again now" only when none are waiting, because the redirect leaves the page and its memory. It appears only when the provider
  told us `expires_in`. Back-channel logout is a separate path, below. Tested with a fake token endpoint only; a real provider may need
  settings (CORS on the token endpoint, redirect registration, an `audience` parameter) that only a staging sign-in will show.

## Back-channel logout (addendum)

When the provider ends a session it can POST a logout token to `POST /api/v1/oidc/backchannel-logout` (OpenID Connect Back-Channel
Logout 1.0: `application/x-www-form-urlencoded`, field `logout_token`). The token is signed by the same keys as an access token. Its
audience is the browser client id (`HOMEREACH_OIDC_CLIENT_ID`), not the API audience. It must not carry `nonce`. With the client id
unset, which is the default, the address answers 404 and nothing is stored.

What is stored, in `session_revocation` (migration 0013, no tenant column and no row-level security, like `system_state`), is the
session id when the token has one, otherwise the subject. The logout token itself is not stored, logged or returned, and its id is
kept only so the same token is rejected the second time. The row lasts as long as an access token is allowed to (`HOMEREACH_OIDC_MAX_TOKEN_LIFETIME_SECONDS`),
which is longer than the logout token, because the access token can still be presented after the logout token has expired. Every
API instance reads the same table, so a logout received by one ends the session on the others. The development token does not consult
the table.

A logout that names a session ends that session only. An access token that does not carry `sid` is not ended by it; ending every
session for the person requires a logout token with no `sid`. That is the spec, and it is why the staging drill checks that the
access token carries `sid`. The next request is refused with the same answer as any revoked session, and that refusal is in the
audit chain. The logout itself has no tenant (the token does not carry one), so the chain entry is the refusal, not the logout.

The route is unauthenticated: the signature is the credential. The body is size-limited like any other request. An edge limit in
front of it is still hosting (OPS-8). Nothing here points the service at Microsoft, and no tenant is connected.

## Identity counters (addendum)

Each API process counts OIDC tokens it verified (`homereach_identity_authentications_total`: `accepted` or `revoked`) and access
tokens it refused (`homereach_identity_rejections_total`, by reason code). `revoked` means the token verified and the session was
then ended (local suspension, back-channel logout, staff sign-out, or the in-memory set). A refusal is still the generic 401; the reason is the
metric label and the `oidc rejected` log line, never the response. The development token is not counted. These are not interactive
sign-ins: the provider owns that count, and a person who stays signed in is counted on every request. The counters reset when the
process restarts. There is no alert (`observability.md`).

## Staff sign-out (addendum)

Signing out of the browser used to drop the access token only in that tab. A copy of the token kept working until it expired, unless the provider separately called back-channel logout. Sign-out now posts that token to `POST /api/v1/session/end` first (Authorization header, empty body, at most 3 seconds). The API writes the token id, and the provider session id when the token has one, into the same `session_revocation` table. Every instance then refuses it. A different session for the same person keeps working. Quiet renewal posts the same address with `{"scope":"token"}` and the access token it is replacing, which ends that token only: the new token in the same provider session keeps working, and a copy of the old one does not. A token with neither `jti` nor `sid` cannot be named, so only the browser copy is dropped and the token keeps working until it expires. A person with no mapped role can still end the token they hold. A machine token cannot. The development token is ended only in the process that received the call. The token, its id and the session id are not logged or returned. No new setting and no migration. No live provider is connected.

## Consequences

- `PyJWT[crypto]` (and `cryptography`) join the runtime dependencies and the container image.
- Production configuration grows by a handful of variables, documented in `docs/configuration.md` and checked by a test.
- The mock provider in `backend/tests/mock_idp.py` is the contract test for any real provider: if a real provider's tokens do
  not pass the same cases, adjust the configuration, not the checks.
