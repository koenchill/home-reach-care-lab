/** Browser side of OIDC sign-in: authorization code with PKCE, as a public client (no client secret exists in the browser).
 *
 *  What is and is not kept. The access token, and a refresh token if the provider issues one, go to the caller and are held in memory
 *  only (never storage, a URL or a log); renewal uses the refresh token and takes the provider's replacement (rotation) when it sends one. The one thing written to browser
 *  storage is the short-lived "pending" record (PKCE verifier, state, nonce, where to return to), in sessionStorage, because a
 *  full-page redirect to the provider loses memory. It holds no credential, is removed the moment the provider sends the user
 *  back (whether or not sign-in succeeds), and expires after ten minutes. The id token is read once for its nonce and dropped.
 *
 *  The API validates the access token itself (issuer, audience, signature, MFA); nothing here replaces that. */
import { challengeFor, randomToken } from "./pkce";

export interface OidcConfig {
  authorizeUrl: string;
  tokenUrl: string;
  clientId: string;
  redirectUri: string;
  scope: string;
  audience: string | null;
  logoutUrl: string | null;
  /** RFC 7009 revocation endpoint. Sign-out posts the refresh token here when one is held. Null means sign-out only drops it locally. */
  revocationUrl: string | null;
  /** The longest a person stays signed in by quiet renewal, counted from the interactive sign-in. Only matters when the provider
   *  issues a refresh token (scope `offline_access` at most providers). */
  maxSessionMs: number;
}

export type SignInFailure = "denied" | "expired" | "mismatch" | "exchange" | "network";

export class SignInError extends Error {
  constructor(public readonly failure: SignInFailure) {
    super(`sign-in failed: ${failure}`);
    this.name = "SignInError";
  }
}

export interface Callback {
  code: string | null;
  state: string | null;
  denied: boolean;
}

export interface SignedIn {
  accessToken: string;
  expiresInSeconds: number;
  returnTo: string | null;
  /** Present only if the provider issued one. The caller keeps it in memory and nowhere else. */
  refreshToken: string | null;
}

export interface Renewed {
  accessToken: string;
  expiresInSeconds: number;
  /** The provider's replacement (rotation), or null if it sent none and the old one stays in use. */
  refreshToken: string | null;
}

/** `permanent` means the provider refused the refresh token (expired, revoked, already used): stop trying. Otherwise try again. */
export class RenewError extends Error {
  constructor(public readonly permanent: boolean) {
    super(permanent ? "renewal refused" : "renewal failed");
    this.name = "RenewError";
  }
}

export const PENDING_KEY = "hr.oidc.pending";
export const PENDING_TTL_MS = 10 * 60 * 1000;
export const DEFAULT_MAX_SESSION_MINUTES = 8 * 60;
const DEFAULT_EXPIRES_IN = 900; // used only if the provider omits expires_in; the API's own expiry check is what really ends a session
/** How long sign-out waits for the revocation endpoint before it continues anyway. */
export const REVOKE_TIMEOUT_MS = 3_000;
const SAFE_RETURN = /^#\/[A-Za-z0-9/_\-.~%]*$/;
const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

type Env = Record<string, string | undefined>;

function checkUrl(name: string, value: string): string | null {
  let u: URL;
  try {
    u = new URL(value);
  } catch {
    return `${name} is not a valid URL`;
  }
  if (u.protocol !== "https:" && !(u.protocol === "http:" && LOCAL_HOSTS.has(u.hostname))) return `${name} must use https`;
  if (u.username || u.password) return `${name} must not contain credentials`;
  return null;
}

/** Reads the build-time settings (`VITE_OIDC_*`). No settings at all means "not configured" (development token entry only).
 *  Partly set or malformed settings are reported by name, never echoing values, and sign-in stays off. */
export function readConfig(env: Env, origin: string): { config: OidcConfig | null; problem: string | null } {
  const get = (k: string) => (env[`VITE_OIDC_${k}`] ?? "").trim();
  const any = ["AUTHORIZE_URL", "TOKEN_URL", "CLIENT_ID", "REDIRECT_URI", "SCOPE", "AUDIENCE", "LOGOUT_URL", "REVOCATION_URL", "MAX_SESSION_MINUTES"].some((k) => get(k));
  if (!any) return { config: null, problem: null };
  const missing = ["AUTHORIZE_URL", "TOKEN_URL", "CLIENT_ID"].filter((k) => !get(k));
  if (missing.length) return { config: null, problem: `missing ${missing.map((k) => `VITE_OIDC_${k}`).join(", ")}` };
  const redirectUri = get("REDIRECT_URI") || `${origin}/`;
  const logoutUrl = get("LOGOUT_URL") || null;
  const revocationUrl = get("REVOCATION_URL") || null;
  const problem =
    checkUrl("VITE_OIDC_AUTHORIZE_URL", get("AUTHORIZE_URL")) ??
    checkUrl("VITE_OIDC_TOKEN_URL", get("TOKEN_URL")) ??
    checkUrl("VITE_OIDC_REDIRECT_URI", redirectUri) ??
    (logoutUrl ? checkUrl("VITE_OIDC_LOGOUT_URL", logoutUrl) : null) ??
    (revocationUrl ? checkUrl("VITE_OIDC_REVOCATION_URL", revocationUrl) : null);
  if (problem) return { config: null, problem };
  const scope = get("SCOPE") || "openid";
  if (!scope.split(/\s+/).includes("openid")) return { config: null, problem: "VITE_OIDC_SCOPE must include openid" };
  const rawMax = get("MAX_SESSION_MINUTES");
  const maxMinutes = rawMax ? Number(rawMax) : DEFAULT_MAX_SESSION_MINUTES;
  if (!Number.isInteger(maxMinutes) || maxMinutes < 5 || maxMinutes > 24 * 60) return { config: null, problem: "VITE_OIDC_MAX_SESSION_MINUTES must be a whole number from 5 to 1440" };
  return {
    config: {
      authorizeUrl: get("AUTHORIZE_URL"), tokenUrl: get("TOKEN_URL"), clientId: get("CLIENT_ID"), redirectUri, scope, audience: get("AUDIENCE") || null, logoutUrl, revocationUrl,
      maxSessionMs: maxMinutes * 60_000,
    },
    problem: null,
  };
}

interface Pending {
  state: string;
  verifier: string;
  nonce: string;
  returnTo: string | null;
  at: number;
}

/** Starts sign-in: keeps the pending record, then sends the browser to the provider. */
export async function beginSignIn(cfg: OidcConfig, store: Storage, navigate: (url: string) => void, returnTo: string | null, now = Date.now()): Promise<void> {
  const verifier = randomToken();
  const pending: Pending = {
    state: randomToken(),
    verifier,
    nonce: randomToken(),
    returnTo: returnTo && SAFE_RETURN.test(returnTo) ? returnTo : null,
    at: now,
  };
  const url = new URL(cfg.authorizeUrl);
  const q = url.searchParams;
  q.set("response_type", "code");
  q.set("client_id", cfg.clientId);
  q.set("redirect_uri", cfg.redirectUri);
  q.set("scope", cfg.scope);
  q.set("state", pending.state);
  q.set("nonce", pending.nonce);
  q.set("code_challenge", await challengeFor(verifier));
  q.set("code_challenge_method", "S256");
  if (cfg.audience) q.set("audience", cfg.audience);
  store.setItem(PENDING_KEY, JSON.stringify(pending));
  navigate(url.toString());
}

/** Looks for the provider's redirect in the page's query string (`?code=&state=` or `?error=`). */
export function readCallback(search: string): Callback | null {
  const q = new URLSearchParams(search);
  const code = q.get("code");
  const state = q.get("state");
  const error = q.get("error");
  if (!code && !error) return null;
  return { code, state, denied: error !== null };
}

function takePending(store: Storage): Pending | null {
  const raw = store.getItem(PENDING_KEY);
  store.removeItem(PENDING_KEY); // single use, whatever happens next
  if (!raw) return null;
  try {
    const p = JSON.parse(raw) as Partial<Pending>;
    if (typeof p.state !== "string" || typeof p.verifier !== "string" || typeof p.nonce !== "string" || typeof p.at !== "number") return null;
    return { state: p.state, verifier: p.verifier, nonce: p.nonce, at: p.at, returnTo: typeof p.returnTo === "string" && SAFE_RETURN.test(p.returnTo) ? p.returnTo : null };
  } catch {
    return null;
  }
}

function sameValue(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function nonceOf(idToken: string): string | null {
  const part = idToken.split(".")[1];
  if (!part) return null;
  try {
    const b64 = part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "=");
    const claims = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(b64), (c) => c.charCodeAt(0)))) as { nonce?: unknown };
    return typeof claims.nonce === "string" ? claims.nonce : null;
  } catch {
    return null;
  }
}

/** Finishes sign-in after the provider redirects back: checks `state`, exchanges the code (with the verifier) at the token
 *  endpoint, and returns the access token. Throws `SignInError` with a coarse reason; provider error text is never surfaced. */
export async function completeSignIn(cfg: OidcConfig, cb: Callback, store: Storage, fetchImpl: typeof fetch, now = Date.now()): Promise<SignedIn> {
  const pending = takePending(store);
  if (!pending) throw new SignInError("expired");
  if (now - pending.at > PENDING_TTL_MS || now < pending.at) throw new SignInError("expired");
  if (!cb.state || !sameValue(cb.state, pending.state)) throw new SignInError("mismatch");
  if (cb.denied || !cb.code) throw new SignInError("denied");

  const body = new URLSearchParams({
    grant_type: "authorization_code",
    code: cb.code,
    redirect_uri: cfg.redirectUri,
    client_id: cfg.clientId,
    code_verifier: pending.verifier,
  });
  let res: Response;
  try {
    res = await fetchImpl(cfg.tokenUrl, {
      method: "POST",
      headers: { "content-type": "application/x-www-form-urlencoded", accept: "application/json" },
      body: body.toString(),
      cache: "no-store",
      credentials: "omit",
      referrerPolicy: "no-referrer",
    });
  } catch {
    throw new SignInError("network");
  }
  if (!res.ok) throw new SignInError("exchange");
  let json: { access_token?: unknown; token_type?: unknown; expires_in?: unknown; id_token?: unknown; refresh_token?: unknown };
  try {
    json = (await res.json()) as typeof json;
  } catch {
    throw new SignInError("exchange");
  }
  if (typeof json.access_token !== "string" || !json.access_token.trim()) throw new SignInError("exchange");
  if (typeof json.token_type !== "string" || json.token_type.toLowerCase() !== "bearer") throw new SignInError("exchange");
  if (typeof json.id_token === "string") {
    const n = nonceOf(json.id_token);
    if (n === null || !sameValue(n, pending.nonce)) throw new SignInError("mismatch");
  }
  const expiresIn = typeof json.expires_in === "number" && json.expires_in > 0 ? Math.floor(json.expires_in) : DEFAULT_EXPIRES_IN;
  const refreshToken = typeof json.refresh_token === "string" && json.refresh_token.trim() ? json.refresh_token : null;
  return { accessToken: json.access_token, expiresInSeconds: expiresIn, returnTo: pending.returnTo, refreshToken };
}

/** Asks the token endpoint for a new access token with the refresh token held in memory. Throws `RenewError`; provider error text is
 *  never surfaced. A refusal (400, 401, 403) is permanent; a network failure, 429 or a server error is worth retrying. */
export async function renewSession(cfg: OidcConfig, refreshToken: string, fetchImpl: typeof fetch): Promise<Renewed> {
  const body = new URLSearchParams({ grant_type: "refresh_token", refresh_token: refreshToken, client_id: cfg.clientId });
  let res: Response;
  try {
    res = await fetchImpl(cfg.tokenUrl, {
      method: "POST",
      headers: { "content-type": "application/x-www-form-urlencoded", accept: "application/json" },
      body: body.toString(),
      cache: "no-store",
      credentials: "omit",
      referrerPolicy: "no-referrer",
    });
  } catch {
    throw new RenewError(false);
  }
  if (!res.ok) throw new RenewError(res.status === 400 || res.status === 401 || res.status === 403);
  let json: { access_token?: unknown; token_type?: unknown; expires_in?: unknown; refresh_token?: unknown };
  try {
    json = (await res.json()) as typeof json;
  } catch {
    throw new RenewError(false);
  }
  if (typeof json.access_token !== "string" || !json.access_token.trim()) throw new RenewError(true);
  if (typeof json.token_type !== "string" || json.token_type.toLowerCase() !== "bearer") throw new RenewError(true);
  const expiresIn = typeof json.expires_in === "number" && json.expires_in > 0 ? Math.floor(json.expires_in) : DEFAULT_EXPIRES_IN;
  const next = typeof json.refresh_token === "string" && json.refresh_token.trim() ? json.refresh_token : null;
  return { accessToken: json.access_token, expiresInSeconds: expiresIn, refreshToken: next };
}

/** Our API. Sign-out posts the access token here, with no body, before dropping it. Same origin as the rest of the app. */
export const SESSION_END_PATH = "/api/v1/session/end";
/** How long sign-out waits for the API to accept the end. Past this, sign-out continues and the token may work until it expires. */
export const SESSION_END_TIMEOUT_MS = 3_000;

/** Tells the API to refuse this access token from now on, on every instance. `session` (sign-out) also ends the provider
 *  session when the token names one. `token` (quiet renewal) ends only this access token, so the replacement keeps working.
 *  The token goes in the Authorization header, never the URL. A 204, or a 401 (it was already refused), counts as done.
 *  Anything else, including a wait past `SESSION_END_TIMEOUT_MS`, returns false and does not throw. The response body is not read. */
export async function endApiSession(accessToken: string, fetchImpl: typeof fetch, scope: "session" | "token" = "session"): Promise<boolean> {
  if (!accessToken.trim()) return false;
  const ctrl = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const headers: Record<string, string> = { authorization: `Bearer ${accessToken}` };
  if (scope === "token") headers["content-type"] = "application/json";
  const attempt = fetchImpl(SESSION_END_PATH, {
    method: "POST",
    headers,
    body: scope === "token" ? JSON.stringify({ scope: "token" }) : undefined,
    cache: "no-store",
    credentials: "omit",
    redirect: "error",
    referrerPolicy: "no-referrer",
    signal: ctrl.signal,
  });
  const limited = new Promise<Response>((resolve, reject) => {
    timer = setTimeout(() => {
      ctrl.abort();
      reject(new Error("timeout"));
    }, SESSION_END_TIMEOUT_MS);
    attempt.then(
      (res) => {
        clearTimeout(timer);
        resolve(res);
      },
      () => {
        clearTimeout(timer);
        reject(new Error("session end failed"));
      },
    );
  });
  try {
    const res = await limited;
    return res.status === 204 || res.status === 401;
  } catch {
    return false;
  }
}

/** Tells the provider to invalidate the refresh token held in memory (RFC 7009). A public client: the body carries the token, a type hint
 *  and the client id, and no secret. The token is never put in the URL. A missing endpoint, a refusal, a network error or a wait past
 *  `REVOKE_TIMEOUT_MS` returns false and does not throw; sign-out continues either way. The response body is not read. */
export async function revokeRefreshToken(cfg: OidcConfig, refreshToken: string, fetchImpl: typeof fetch): Promise<boolean> {
  if (!cfg.revocationUrl || !refreshToken.trim()) return false;
  try {
    return await postRevocation(cfg.revocationUrl, refreshToken, cfg.clientId, fetchImpl);
  } catch {
    return false;
  }
}

async function postRevocation(url: string, refreshToken: string, clientId: string, fetchImpl: typeof fetch): Promise<boolean> {
  const body = new URLSearchParams({ token: refreshToken, token_type_hint: "refresh_token", client_id: clientId });
  const ctrl = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const attempt = fetchImpl(url, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: body.toString(),
    cache: "no-store",
    credentials: "omit",
    referrerPolicy: "no-referrer",
    signal: ctrl.signal,
  });
  // Settle even when the fetch implementation ignores the abort signal, so sign-out is never stuck on the provider.
  const limited = new Promise<Response>((resolve, reject) => {
    timer = setTimeout(() => {
      ctrl.abort();
      reject(new Error("timeout"));
    }, REVOKE_TIMEOUT_MS);
    attempt.then(
      (res) => {
        clearTimeout(timer);
        resolve(res);
      },
      () => {
        clearTimeout(timer);
        reject(new Error("revocation failed"));
      },
    );
  });
  return (await limited).ok;
}

/** Where to send the browser to end the provider's own session as well (optional; only if the provider offers it). */
export function logoutLocation(cfg: OidcConfig): string | null {
  if (!cfg.logoutUrl) return null;
  const u = new URL(cfg.logoutUrl);
  u.searchParams.set("client_id", cfg.clientId);
  u.searchParams.set("post_logout_redirect_uri", cfg.redirectUri);
  return u.toString();
}
