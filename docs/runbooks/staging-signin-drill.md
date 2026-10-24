# Runbook: first real sign-in and renewal in staging

Status: **draft, unapproved, not yet run.** Owner: platform lead with the security lead (H0.3). This is the drill that closes the
"tested against a fake provider only" limit of ID-1 (`../adr/0004-oidc-identity.md`, `../roadmap.md`). It needs a real identity
provider and a staging deployment (H2.1); neither exists yet. Use **synthetic data and test accounts only**. Nothing here approves the
system for real patients.

Settings referred to are in `../configuration.md` (OIDC and Browser sign-in).

## Before you start

- A staging deployment of the API and the web build, over https, with `HOMEREACH_ENV=production` semantics (the same startup checks).
- A **public client** registered at the provider: authorization code with PKCE required, the staging redirect address registered
  exactly, no client secret, `offline_access` allowed, refresh token **rotation** enabled.
- Four test accounts, none of them real people: one per mapped group you intend to use, one in **no** mapped group, one in the mapped
  group of a **different** tenant, and one without MFA enrolled (if the provider lets you create one).
- Short token lifetimes **in staging only** (for example 5 minutes for the access token) so renewal can be watched in minutes, and
  `VITE_OIDC_MAX_SESSION_MINUTES=10` for the cap step. Put the production values back afterwards.
- Access to the API log (reason codes appear there, never in the response).

## Step 0: read what the provider advertises

```text
python scripts/check_oidc_provider.py https://<issuer>
```

Fix any `[FAIL]` before going on. A `[warn]` for refresh tokens means quiet renewal cannot work with this provider as configured.
The output is what the provider *advertises*; the rest of this drill is what it *does*. Copy the candidate settings into the staging
configuration and review each one; do not paste them unread.

## Step 1: sign in

| # | Do | Expect | Pass? |
| --- | --- | --- | --- |
| 1.1 | Open the staging address signed out | "Sign in" is offered; there is no token box | |
| 1.2 | Sign in with the mapped-group account (with MFA) | Redirect to the provider, back to the application, signed in, address bar free of `code` and `state` | |
| 1.3 | Open the workspace and the audit view as that role | Works; `homereach_identity_rejections_total` does not move, and the API log shows no `oidc rejected` line | |
| 1.4 | Sign in with the account in **no** mapped group | Signed in but cannot do anything role-gated (a group that is not mapped grants nothing; this is not a rejection) | |
| 1.5 | Sign in with the other tenant's account | Sees only its own tenant's data; never the first tenant's | |
| 1.6 | Sign in with the no-MFA account, if one exists | Every call answers `401 invalid or expired credentials`; `homereach_identity_rejections_total{reason="mfa_required"}` increases, and the log says `mfa_required` | |
| 1.7 | If any call returns 401 for a good account | Read `homereach_identity_rejections_total` (the same reason is in the log): `audience` (set `HOMEREACH_OIDC_AUDIENCE` and `VITE_OIDC_AUDIENCE`), `issuer` (use the issuer the token carries), `bad_tenant` (`HOMEREACH_OIDC_TENANT_CLAIM`), `lifetime_too_long` (token lifetime above `HOMEREACH_OIDC_MAX_TOKEN_LIFETIME_SECONDS`), `unknown_kid` or `jwks_unavailable` (JWKS address) | |

If the browser console shows a blocked request to the token endpoint, the provider is missing a CORS allowance for the staging
origin. That is a provider setting, not a code defect.

## Step 2: renewal

Sign in as the mapped-group account and leave the page open **without touching it**.

| # | Do | Expect | Pass? |
| --- | --- | --- | --- |
| 2.1 | Wait for one access-token lifetime | No warning strip appears; the session continues past the first token's end | |
| 2.2 | In the provider's log or the browser's network panel, count token requests | One `grant_type=refresh_token` request about a minute before each expiry; each answer carries a **different** refresh token (rotation). If the same one comes back the provider is not rotating: record that, and decide whether it is acceptable | |
| 2.3 | Search browser storage (local, session, cookies) for the refresh token and the access token | Neither is there (only the short-lived sign-in record exists, and only during the redirect) | |
| 2.4 | Wait past `VITE_OIDC_MAX_SESSION_MINUTES` | Renewal stops at the cap; the warning strip appears five minutes before the last token ends; then the session ends | |
| 2.5 | Sign in again; at the provider, revoke that user's sessions or refresh tokens; wait for the next renewal | The provider refuses (400, 401 or 403); renewal stops; the warning appears; the session ends with the current token | |
| 2.6 | Sign in; block the network for 30 seconds around a renewal, then restore it | The application retries every 15 seconds and recovers if the token has not yet ended | |
| 2.7 | Sign in; suspend the account in Access review (needs two administrators to restore later) | The next request is refused whatever the token says (suspension is checked on every request) | |

## Step 3: sign out

| # | Do | Expect | Pass? |
| --- | --- | --- | --- |
| 3.1 | Sign out | Back to signed out; protected requests fail | |
| 3.2 | Press "back" or open the application again | Provider may sign you in without a prompt unless `VITE_OIDC_LOGOUT_URL` is set and honoured; **record which happens** | |
| 3.3 | At the provider, check whether the refresh token from the signed-out session is still valid | With `VITE_OIDC_REVOCATION_URL` set (Entra publishes this; the provider check names it), the token is no longer usable. With it unset, record whether it still works and for how long | |
| 3.4 | Register `POST /api/v1/oidc/backchannel-logout` at the provider, set `HOMEREACH_OIDC_CLIENT_ID` to the same client id, end the session at the provider, then call the API with the access token that was still in memory | The API refuses it. Confirm the access token contains `sid` (a logout that names a session does not reach a token without one; a logout with no `sid` ends every session for that person). With the client id unset, record that the token keeps working until it expires. The provider check says whether back-channel logout is advertised | |
| 3.5 | Sign in, copy the access token, sign out, and call the API with that copy without waiting for the provider | The API refuses it, on every instance. This does not need `HOMEREACH_OIDC_CLIENT_ID`. If the token had neither `jti` nor `sid`, record that it kept working until it expired | |

## Record the result

Write the date, the provider and version, the staging build, and the outcome of each row here, and file every failure as a roadmap
item. A failed row is a finding, not a reason to loosen the checks (`../adr/0004-oidc-identity.md`, Consequences: adjust the
configuration, not the checks).

| Date | Provider | Build | Rows failed | Findings filed | Run by |
| --- | --- | --- | --- | --- | --- |
| *not yet run* | | | | | |

## What this drill does not show

- Behaviour under real users, real devices or a real provider outage beyond the 30-second block in 2.6.
- A live provider calling back-channel logout, until row 3.4 is run against that provider. The route itself is built.
- `frame-ancestors` on the staff page. The built page sets the rest of the Content-Security-Policy (scripts and connections). A meta tag cannot set `frame-ancestors`; check that the host sends it (`../configuration.md`).
- Anything about usability with the real reviewers (GOV-*).
