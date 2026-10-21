import { describe, expect, it, vi } from "vitest";
import { beginSignIn, completeSignIn, logoutLocation, PENDING_KEY, PENDING_TTL_MS, readCallback, readConfig, SignInError, type OidcConfig } from "./oidc";
import { challengeFor, randomToken } from "./pkce";

const CFG: OidcConfig = {
  authorizeUrl: "https://idp.example.org/authorize",
  tokenUrl: "https://idp.example.org/token",
  clientId: "homereach-web",
  redirectUri: "https://app.example.org/",
  scope: "openid",
  audience: null,
  logoutUrl: null,
};

function memoryStore(): Storage {
  const m = new Map<string, string>();
  return {
    get length() {
      return m.size;
    },
    clear: () => m.clear(),
    getItem: (k) => m.get(k) ?? null,
    key: (i) => [...m.keys()][i] ?? null,
    removeItem: (k) => void m.delete(k),
    setItem: (k, v) => void m.set(k, v),
  };
}

const jwt = (claims: object) => `h.${btoa(JSON.stringify(claims)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")}.s`;

async function started(store: Storage, now = 1_000_000) {
  let url = "";
  await beginSignIn(CFG, store, (u) => (url = u), "#/referrals/S-101", now);
  const q = new URL(url).searchParams;
  return { q, pending: JSON.parse(store.getItem(PENDING_KEY) ?? "null") as { state: string; verifier: string; nonce: string; returnTo: string | null } };
}

function tokenEndpoint(reply: (body: URLSearchParams) => Response | Promise<Response>) {
  const calls: { url: string; init: RequestInit; body: URLSearchParams }[] = [];
  const fn = vi.fn(async (url: RequestInfo | URL, init: RequestInit = {}) => {
    const body = new URLSearchParams(String(init.body));
    calls.push({ url: String(url), init, body });
    return reply(body);
  });
  return { fetch: fn as unknown as typeof fetch, calls };
}
const ok = (extra: object = {}) => new Response(JSON.stringify({ access_token: "AT-1", token_type: "Bearer", expires_in: 600, ...extra }), { status: 200 });

describe("PKCE", () => {
  it("matches the RFC 7636 appendix B example", async () => {
    expect(await challengeFor("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")).toBe("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
  });

  it("makes long, url-safe, different random tokens", () => {
    const a = randomToken();
    expect(a).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(randomToken()).not.toBe(a);
  });
});

describe("settings", () => {
  const origin = "https://app.example.org";
  it("is off when nothing is set, and says so rather than guessing", () => {
    expect(readConfig({}, origin)).toEqual({ config: null, problem: null });
  });

  it("builds a config with defaults for the redirect and scope", () => {
    const r = readConfig({ VITE_OIDC_AUTHORIZE_URL: CFG.authorizeUrl, VITE_OIDC_TOKEN_URL: CFG.tokenUrl, VITE_OIDC_CLIENT_ID: "c" }, origin);
    expect(r.problem).toBeNull();
    expect(r.config).toMatchObject({ redirectUri: "https://app.example.org/", scope: "openid", audience: null, logoutUrl: null });
  });

  it.each([
    ["a missing client id", { VITE_OIDC_AUTHORIZE_URL: CFG.authorizeUrl, VITE_OIDC_TOKEN_URL: CFG.tokenUrl }, /VITE_OIDC_CLIENT_ID/],
    ["plain http to a real host", { VITE_OIDC_AUTHORIZE_URL: "http://idp.example.org/a", VITE_OIDC_TOKEN_URL: CFG.tokenUrl, VITE_OIDC_CLIENT_ID: "c" }, /AUTHORIZE_URL must use https/],
    ["credentials in a url", { VITE_OIDC_AUTHORIZE_URL: "https://u:p@idp.example.org/a", VITE_OIDC_TOKEN_URL: CFG.tokenUrl, VITE_OIDC_CLIENT_ID: "c" }, /must not contain credentials/],
    ["a scope without openid", { VITE_OIDC_AUTHORIZE_URL: CFG.authorizeUrl, VITE_OIDC_TOKEN_URL: CFG.tokenUrl, VITE_OIDC_CLIENT_ID: "c", VITE_OIDC_SCOPE: "profile" }, /openid/],
  ])("refuses %s, naming the setting and never echoing a value", (_n, env, pattern) => {
    const r = readConfig(env, origin);
    expect(r.config).toBeNull();
    expect(r.problem).toMatch(pattern);
    expect(r.problem).not.toMatch(/p@idp|example\.org\/a/);
  });

  it("allows http only for localhost, for development", () => {
    const r = readConfig({ VITE_OIDC_AUTHORIZE_URL: "http://localhost:9000/a", VITE_OIDC_TOKEN_URL: "http://127.0.0.1:9000/t", VITE_OIDC_CLIENT_ID: "c" }, "http://localhost:5173");
    expect(r.problem).toBeNull();
  });
});

describe("starting sign-in", () => {
  it("asks for a code with an S256 challenge, state and nonce, and keeps only a credential-free record", async () => {
    const store = memoryStore();
    const { q, pending } = await started(store);
    expect(Object.fromEntries(q)).toMatchObject({
      response_type: "code", client_id: "homereach-web", redirect_uri: "https://app.example.org/", scope: "openid", code_challenge_method: "S256",
    });
    expect(q.get("state")).toBe(pending.state);
    expect(q.get("nonce")).toBe(pending.nonce);
    expect(q.get("code_challenge")).toBe(await challengeFor(pending.verifier));
    expect(q.get("code_challenge")).not.toBe(pending.verifier);
    expect(q.has("code_verifier")).toBe(false);
    expect(store.length).toBe(1);
    expect(pending.returnTo).toBe("#/referrals/S-101");
  });

  it("sends the audience when one is configured", async () => {
    let url = "";
    await beginSignIn({ ...CFG, audience: "api://homereach" }, memoryStore(), (u) => (url = u), null);
    expect(new URL(url).searchParams.get("audience")).toBe("api://homereach");
  });

  it("drops a return path that is not an in-app route", async () => {
    const store = memoryStore();
    await beginSignIn(CFG, store, () => undefined, "https://evil.example/#/x");
    expect(JSON.parse(store.getItem(PENDING_KEY) ?? "{}").returnTo).toBeNull();
  });
});

describe("reading the redirect", () => {
  it("recognises a code, an error, and nothing", () => {
    expect(readCallback("?code=abc&state=xyz")).toEqual({ code: "abc", state: "xyz", denied: false });
    expect(readCallback("?error=access_denied&state=xyz")).toEqual({ code: null, state: "xyz", denied: true });
    expect(readCallback("?utm=1")).toBeNull();
    expect(readCallback("")).toBeNull();
  });
});

describe("finishing sign-in", () => {
  it("exchanges the code with the verifier, returns the token and spends the record", async () => {
    const store = memoryStore();
    const { pending, q } = await started(store);
    const ep = tokenEndpoint(() => ok({ id_token: jwt({ nonce: pending.nonce }) }));
    const r = await completeSignIn(CFG, { code: "CODE-1", state: pending.state, denied: false }, store, ep.fetch, 1_000_500);
    expect(r).toEqual({ accessToken: "AT-1", expiresInSeconds: 600, returnTo: "#/referrals/S-101" });
    expect(ep.calls).toHaveLength(1);
    const call = ep.calls[0];
    expect(call?.url).toBe(CFG.tokenUrl);
    expect(Object.fromEntries(call?.body ?? [])).toEqual({
      grant_type: "authorization_code", code: "CODE-1", redirect_uri: CFG.redirectUri, client_id: "homereach-web", code_verifier: pending.verifier,
    });
    expect(await challengeFor(call?.body.get("code_verifier") ?? "")).toBe(q.get("code_challenge"));
    expect(call?.init).toMatchObject({ method: "POST", credentials: "omit", referrerPolicy: "no-referrer", cache: "no-store" });
    expect(store.length).toBe(0);
  });

  it("cannot be replayed: the record is single-use", async () => {
    const store = memoryStore();
    const { pending } = await started(store);
    const ep = tokenEndpoint(() => ok());
    await completeSignIn(CFG, { code: "c", state: pending.state, denied: false }, store, ep.fetch, 1_000_500);
    await expect(completeSignIn(CFG, { code: "c", state: pending.state, denied: false }, store, ep.fetch, 1_000_600)).rejects.toMatchObject({ failure: "expired" });
    expect(ep.calls).toHaveLength(1);
  });

  it("refuses a different state, without calling the provider, and still spends the record", async () => {
    const store = memoryStore();
    await started(store);
    const ep = tokenEndpoint(() => ok());
    await expect(completeSignIn(CFG, { code: "c", state: "not-the-state", denied: false }, store, ep.fetch, 1_000_500)).rejects.toMatchObject({ failure: "mismatch" });
    expect(ep.calls).toHaveLength(0);
    expect(store.length).toBe(0);
  });

  it("refuses when there is no record (another tab, cleared storage) or it is too old", async () => {
    const ep = tokenEndpoint(() => ok());
    await expect(completeSignIn(CFG, { code: "c", state: "s", denied: false }, memoryStore(), ep.fetch)).rejects.toMatchObject({ failure: "expired" });
    const store = memoryStore();
    const { pending } = await started(store, 1_000_000);
    await expect(completeSignIn(CFG, { code: "c", state: pending.state, denied: false }, store, ep.fetch, 1_000_000 + PENDING_TTL_MS + 1)).rejects.toMatchObject({ failure: "expired" });
    expect(ep.calls).toHaveLength(0);
  });

  it("reports a refusal at the provider as 'denied' and never surfaces provider text", async () => {
    const store = memoryStore();
    const { pending } = await started(store);
    const ep = tokenEndpoint(() => ok());
    const e = await completeSignIn(CFG, { code: null, state: pending.state, denied: true }, store, ep.fetch, 1_000_100).catch((x: unknown) => x);
    expect(e).toBeInstanceOf(SignInError);
    expect((e as SignInError).failure).toBe("denied");
    expect(ep.calls).toHaveLength(0);
  });

  it.each([
    ["a provider error", () => new Response("{}", { status: 400 }), "exchange"],
    ["a body that is not JSON", () => new Response("<html>", { status: 200 }), "exchange"],
    ["no access token", () => new Response(JSON.stringify({ token_type: "Bearer" }), { status: 200 }), "exchange"],
    ["a token type that is not bearer", () => ok({ token_type: "mac" }), "exchange"],
  ])("fails safely on %s", async (_n, reply, failure) => {
    const store = memoryStore();
    const { pending } = await started(store);
    const ep = tokenEndpoint(reply);
    await expect(completeSignIn(CFG, { code: "c", state: pending.state, denied: false }, store, ep.fetch, 1_000_100)).rejects.toMatchObject({ failure });
  });

  it("reports an unreachable provider as a network problem", async () => {
    const store = memoryStore();
    const { pending } = await started(store);
    const down = vi.fn(async () => {
      throw new TypeError("failed to fetch");
    }) as unknown as typeof fetch;
    await expect(completeSignIn(CFG, { code: "c", state: pending.state, denied: false }, store, down, 1_000_100)).rejects.toMatchObject({ failure: "network" });
  });

  it("checks the id token's nonce when there is one, and refuses a token minted for another sign-in", async () => {
    const store = memoryStore();
    const { pending } = await started(store);
    const ep = tokenEndpoint(() => ok({ id_token: jwt({ nonce: "somebody-else" }) }));
    await expect(completeSignIn(CFG, { code: "c", state: pending.state, denied: false }, store, ep.fetch, 1_000_100)).rejects.toMatchObject({ failure: "mismatch" });
    const again = memoryStore();
    const second = await started(again);
    const noNonce = tokenEndpoint(() => ok({ id_token: jwt({}) }));
    await expect(completeSignIn(CFG, { code: "c", state: second.pending.state, denied: false }, again, noNonce.fetch, 1_000_100)).rejects.toMatchObject({ failure: "mismatch" });
  });

  it("uses a short default lifetime if the provider omits expires_in", async () => {
    const store = memoryStore();
    const { pending } = await started(store);
    const ep = tokenEndpoint(() => new Response(JSON.stringify({ access_token: "AT", token_type: "bearer" }), { status: 200 }));
    expect((await completeSignIn(CFG, { code: "c", state: pending.state, denied: false }, store, ep.fetch, 1_000_100)).expiresInSeconds).toBe(900);
  });
});

describe("signing out", () => {
  it("has no provider logout unless one is configured, and then names the client and the way back", () => {
    expect(logoutLocation(CFG)).toBeNull();
    const url = new URL(logoutLocation({ ...CFG, logoutUrl: "https://idp.example.org/logout" }) ?? "");
    expect(Object.fromEntries(url.searchParams)).toEqual({ client_id: "homereach-web", post_logout_redirect_uri: "https://app.example.org/" });
  });
});
