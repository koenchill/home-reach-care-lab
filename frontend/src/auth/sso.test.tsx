import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { OfflineQueue } from "../offline/queue";
import { SessionProvider, useSession } from "../state/session";
import { WORKSPACE, expectNoA11yViolations } from "../test/helpers";
import { PENDING_KEY, type OidcConfig } from "./oidc";

const CFG: OidcConfig = {
  authorizeUrl: "https://idp.example.org/authorize",
  tokenUrl: "https://idp.example.org/token",
  clientId: "homereach-web",
  redirectUri: "http://localhost:3000/",
  scope: "openid",
  audience: null,
  logoutUrl: "https://idp.example.org/logout",
  revocationUrl: null,
  maxSessionMs: 8 * 3600_000,
};
const SSO = { config: CFG, problem: null };

beforeEach(() => {
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
});
afterEach(() => {
  vi.restoreAllMocks();
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
});

/** A provider token endpoint plus the app's API, as one fake `fetch`. */
function fakeServer(token: () => Response = () => new Response(JSON.stringify({ access_token: "AT-sso", token_type: "Bearer", expires_in: 600 }), { status: 200 })) {
  const calls: { url: string; method: string; headers: Record<string, string> }[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input);
    calls.push({ url, method: (init.method ?? "GET").toUpperCase(), headers: Object.fromEntries(Object.entries((init.headers ?? {}) as Record<string, string>)) });
    if (url === CFG.tokenUrl) return token();
    if (url === "/api/v1/workspace") return new Response(JSON.stringify(WORKSPACE), { status: 200 });
    if (url === "/api/v1/session/end") return new Response(null, { status: 204 });
    throw new Error(`unexpected request: ${url}`);
  });
  return { fetch: fn as unknown as typeof fetch, calls };
}

function backFromProvider(search: string, pending: object | null = { state: "STATE-1", verifier: "V".repeat(43), nonce: "N".repeat(43), returnTo: null, at: Date.now() }) {
  if (pending) sessionStorage.setItem(PENDING_KEY, JSON.stringify(pending));
  window.history.replaceState(null, "", `/${search}`);
}

function mount(fetchImpl: typeof fetch, props: Partial<Parameters<typeof SessionProvider>[0]> = {}, strict = false) {
  const tree = (
    <SessionProvider fetchImpl={fetchImpl} oidc={SSO} devTokenSignIn={false} {...props}>
      <App />
    </SessionProvider>
  );
  return render(strict ? <StrictMode>{tree}</StrictMode> : tree);
}

describe("single sign-on", () => {
  it("offers the organization sign-in (and not the token box) and sends the browser to the provider", async () => {
    const navigate = vi.fn();
    const server = fakeServer();
    mount(server.fetch, { navigate });
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Access token")).not.toBeInTheDocument();
    await expectNoA11yViolations();
    await userEvent.click(screen.getByRole("button", { name: "Sign in with your organization account" }));
    await waitFor(() => expect(navigate).toHaveBeenCalledOnce());
    const url = new URL(String(navigate.mock.calls[0]?.[0]));
    expect(url.origin + url.pathname).toBe(CFG.authorizeUrl);
    expect(url.searchParams.get("code_challenge_method")).toBe("S256");
    expect(server.calls).toEqual([]);
  });

  it("finishes sign-in after the redirect: exchanges the code once, clears the address bar and storage, and uses the token in memory", async () => {
    backFromProvider("?code=CODE-1&state=STATE-1");
    const server = fakeServer();
    mount(server.fetch);
    await screen.findByRole("table", { name: "Open referrals" });
    expect(window.location.search).toBe("");
    expect(window.location.href).not.toMatch(/code=|state=/);
    expect(sessionStorage.length).toBe(0);
    expect(localStorage.length).toBe(0);
    expect(document.cookie).toBe("");
    expect(server.calls.filter((c) => c.url === CFG.tokenUrl)).toHaveLength(1);
    expect(server.calls.find((c) => c.url === "/api/v1/workspace")?.headers.authorization).toBe("Bearer AT-sso");
    expect(JSON.stringify(sessionStorage) + JSON.stringify(localStorage)).not.toContain("AT-sso");
  });

  it("spends the code only once even when React runs effects twice (StrictMode)", async () => {
    backFromProvider("?code=CODE-1&state=STATE-1");
    const server = fakeServer();
    mount(server.fetch, {}, true);
    await screen.findByRole("table", { name: "Open referrals" });
    expect(server.calls.filter((c) => c.url === CFG.tokenUrl)).toHaveLength(1);
  });

  it("returns to the page the person was on", async () => {
    backFromProvider("?code=CODE-1&state=STATE-1", { state: "STATE-1", verifier: "V".repeat(43), nonce: "N".repeat(43), returnTo: "#/downtime", at: Date.now() });
    const server = fakeServer();
    mount(server.fetch);
    await waitFor(() => expect(window.location.hash).toBe("#/downtime"));
  });

  it("shows a plain, actionable message when the state does not match, and offers to start again", async () => {
    backFromProvider("?code=CODE-1&state=FORGED");
    const server = fakeServer();
    mount(server.fetch);
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be verified");
    expect(server.calls).toEqual([]);
    expect(window.location.search).toBe("");
    expect(sessionStorage.length).toBe(0);
    expect(screen.getByRole("button", { name: "Sign in with your organization account" })).toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("does not pass the provider's own error text to the screen", async () => {
    backFromProvider("?error=access_denied&error_description=Internal%20policy%20X42%20for%20alice&state=STATE-1");
    mount(fakeServer().fetch);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("cancelled or not allowed");
    expect(document.body.textContent).not.toMatch(/X42|alice/);
  });

  it("explains a failed code exchange without leaking the response", async () => {
    backFromProvider("?code=CODE-1&state=STATE-1");
    mount(fakeServer(() => new Response(JSON.stringify({ error: "invalid_grant", error_description: "secret detail" }), { status: 400 })).fetch);
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be completed");
    expect(document.body.textContent).not.toMatch(/secret detail|invalid_grant/);
  });

  it("ends the session when the token's lifetime ends, without waiting for a failed request", async () => {
    backFromProvider("?code=CODE-1&state=STATE-1");
    mount(fakeServer(() => new Response(JSON.stringify({ access_token: "AT", token_type: "Bearer", expires_in: 1 }), { status: 200 })).fetch);
    await screen.findByRole("table", { name: "Open referrals" });
    expect(await screen.findByRole("heading", { name: "Sign in" }, { timeout: 3000 })).toBeInTheDocument();
  });

  it("sign-out clears the token and also ends the provider session when a logout address is configured", async () => {
    backFromProvider("?code=CODE-1&state=STATE-1");
    const navigate = vi.fn();
    const server = fakeServer();
    mount(server.fetch, { navigate });
    await screen.findByRole("table", { name: "Open referrals" });
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    const ended = server.calls.find((c) => c.url === "/api/v1/session/end");
    expect(ended?.method).toBe("POST");
    expect(ended?.headers.authorization).toBe("Bearer AT-sso");
    expect(ended?.url).not.toContain("AT-sso");
    const away = new URL(String(navigate.mock.calls[0]?.[0]));
    expect(away.origin + away.pathname).toBe(CFG.logoutUrl);
    expect(away.searchParams.get("client_id")).toBe("homereach-web");
  });

  it("revokes the refresh token on sign-out before leaving, and still leaves when the provider refuses", async () => {
    backFromProvider("?code=CODE-1&state=STATE-1");
    const navigate = vi.fn();
    const bodies: string[] = [];
    const order: string[] = [];
    const fetchImpl = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const url = String(input);
      if (url === CFG.tokenUrl) return new Response(JSON.stringify({ access_token: "AT-sso", token_type: "Bearer", expires_in: 600, refresh_token: "RT-SECRET" }), { status: 200 });
      if (url === "/api/v1/workspace") return new Response(JSON.stringify(WORKSPACE), { status: 200 });
      if (url === "/api/v1/session/end") {
        order.push("end");
        expect(url).not.toContain("AT-sso");
        expect((init.headers as Record<string, string>).authorization).toBe("Bearer AT-sso");
        return new Response(null, { status: 204 });
      }
      if (url === "https://idp.example.org/revoke") {
        order.push("revoke");
        bodies.push(String(init.body ?? ""));
        return new Response("RT-SECRET", { status: 503 });
      }
      throw new Error(`unexpected request: ${url}`);
    });
    mount(fetchImpl as unknown as typeof fetch, { navigate, oidc: { config: { ...CFG, revocationUrl: "https://idp.example.org/revoke" }, problem: null } });
    await screen.findByRole("table", { name: "Open referrals" });
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    expect(order).toEqual(["end", "revoke"]);
    expect(new URLSearchParams(bodies[0]).get("token")).toBe("RT-SECRET");
    expect(String(navigate.mock.calls[0]?.[0])).not.toContain("RT-SECRET");
    expect(document.body.textContent).not.toContain("RT-SECRET");
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  });

  it("ignores a ?code= in the address when sign-in is not configured", async () => {
    window.history.replaceState(null, "", "/?code=x&state=y");
    const server = fakeServer();
    mount(server.fetch, { oidc: { config: null, problem: null }, devTokenSignIn: true });
    expect(screen.getByLabelText("Access token")).toBeInTheDocument();
    expect(server.calls).toEqual([]);
  });
});

describe("builds without single sign-on", () => {
  it("a production build with nothing configured offers no token box and says sign-in is not set up", async () => {
    mount(fakeServer().fetch, { oidc: { config: null, problem: null }, devTokenSignIn: false });
    expect(screen.queryByLabelText("Access token")).not.toBeInTheDocument();
    expect(screen.getByText(/Sign-in is not set up for this site/)).toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("incorrect settings are reported as a configuration problem, with no value shown", async () => {
    mount(fakeServer().fetch, { oidc: { config: null, problem: "VITE_OIDC_TOKEN_URL must use https" }, devTokenSignIn: false });
    expect(screen.getByRole("alert")).toHaveTextContent("set up incorrectly");
    expect(document.body.textContent).not.toMatch(/VITE_OIDC/);
  });
});

describe("session ending", () => {
  const tokenFor = (seconds: number) => () => new Response(JSON.stringify({ access_token: "AT-sso", token_type: "Bearer", expires_in: seconds }), { status: 200 });
  const signedInFor = async (seconds: number, props: Partial<Parameters<typeof SessionProvider>[0]> = {}, extra: React.ReactNode = null) => {
    backFromProvider("?code=CODE-1&state=STATE-1");
    const server = fakeServer(tokenFor(seconds));
    render(
      <SessionProvider fetchImpl={server.fetch} oidc={SSO} devTokenSignIn={false} {...props}>
        {extra}
        <App />
      </SessionProvider>,
    );
    await screen.findByRole("table", { name: "Open referrals" });
    return server;
  };

  const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }));
  afterEach(() => vi.useRealTimers());

  it("says nothing while there is plenty of time, then warns a few minutes before the token ends, and offers to sign in again", async () => {
    const navigate = vi.fn();
    await signedInFor(600, { navigate });
    expect(screen.queryByText(/Your session ends/)).not.toBeInTheDocument();
    await advance(400_000); // 200 seconds left
    expect(await screen.findByText(/Your session ends in about 4 minutes and is not renewed automatically/)).toBeInTheDocument();
    await expectNoA11yViolations();
    await userEvent.click(screen.getByRole("button", { name: "Sign in again now" }));
    await waitFor(() => expect(navigate).toHaveBeenCalledOnce());
    expect(new URL(String(navigate.mock.calls[0]?.[0])).origin).toBe("https://idp.example.org");
  });

  it("becomes an alert in the last minute, and the sign-in page replaces it when the session ends", async () => {
    await signedInFor(600);
    await advance(550_000);
    const strip = await screen.findByText("Your session ends in under a minute.");
    expect(strip.closest("[role=alert]")).not.toBeNull();
    await advance(60_000);
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByText(/Your session ends/)).not.toBeInTheDocument();
  });

  it("when events are waiting, says they will be lost and does not offer a sign-in that would lose them now", async () => {
    let offline: OfflineQueue | undefined;
    const Probe = () => {
      offline = useSession().offline;
      return null;
    };
    await signedInFor(600, {}, <Probe />);
    const soon = Date.now() + 8 * 3600_000;
    offline?.start(
      { lease_token: "lease-1", expires_at: new Date(soon).toISOString(), allowed_actions: ["check_in", "check_out", "visit_note"], denied_actions: [] },
      [{ appointment_id: "A-1", referral_id: "R-1", start: new Date(Date.now() + 3600_000).toISOString(), end: new Date(Date.now() + 7200_000).toISOString(), state: "source_confirmed", assignment_version: 1 }],
    );
    offline?.record("check_in", "A-1");
    await advance(400_000);
    expect(await screen.findByText(/1 events not yet sent will be lost when it ends/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sign in again now" })).not.toBeInTheDocument();
  });

  it("shows no warning for a development token, whose end is not known", async () => {
    const m = { fetch: fakeServer().fetch };
    render(
      <SessionProvider fetchImpl={m.fetch} oidc={{ config: null, problem: null }} devTokenSignIn>
        <App />
      </SessionProvider>,
    );
    await userEvent.type(screen.getByLabelText("Access token"), "test-token");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByRole("table", { name: "Open referrals" });
    await advance(3_600_000);
    expect(screen.queryByText(/Your session ends/)).not.toBeInTheDocument();
  });
});

describe("quiet renewal", () => {
  type Reply = Response | "network";
  const issued = (n: number) => new Response(JSON.stringify({ access_token: `AT-${n + 1}`, token_type: "Bearer", expires_in: 600, refresh_token: `RT-${n + 1}` }), { status: 200 });

  function renewalServer(onRefresh: (n: number, refreshToken: string) => Reply = (n) => issued(n)) {
    const refreshes: string[] = [];
    const ends: { authorization: string; body: string }[] = [];
    const calls: { url: string; headers: Record<string, string> }[] = [];
    const fn = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const url = String(input);
      calls.push({ url, headers: Object.fromEntries(Object.entries((init.headers ?? {}) as Record<string, string>)) });
      if (url === CFG.tokenUrl) {
        const body = new URLSearchParams(String(init.body));
        if (body.get("grant_type") === "refresh_token") {
          refreshes.push(body.get("refresh_token") ?? "");
          const r = onRefresh(refreshes.length, body.get("refresh_token") ?? "");
          if (r === "network") throw new TypeError("offline");
          return r;
        }
        return new Response(JSON.stringify({ access_token: "AT-1", token_type: "Bearer", expires_in: 600, refresh_token: "RT-1" }), { status: 200 });
      }
      if (url === "/api/v1/workspace") return new Response(JSON.stringify(WORKSPACE), { status: 200 });
      if (url === "/api/v1/session/end") {
        const headers = init.headers as Record<string, string>;
        ends.push({ authorization: headers.authorization ?? "", body: String(init.body ?? "") });
        return new Response(null, { status: 204 });
      }
      throw new Error(`unexpected request: ${url}`);
    });
    const lastSafetyAuth = () => calls.filter((c) => c.url.endsWith("/safety/alerts")).at(-1)?.headers.authorization;
    return { fetch: fn as unknown as typeof fetch, refreshes, calls, ends, lastSafetyAuth };
  }

  async function signIn(server: ReturnType<typeof renewalServer>, config: OidcConfig = CFG) {
    backFromProvider("?code=CODE-1&state=STATE-1");
    render(
      <SessionProvider fetchImpl={server.fetch} oidc={{ config, problem: null }} devTokenSignIn={false}>
        <App />
      </SessionProvider>,
    );
    await screen.findByRole("table", { name: "Open referrals" });
  }
  const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const secondsIn = (s: number, from = 0) => advance((s - from) * 1000);

  beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }));
  afterEach(() => vi.useRealTimers());

  it("renews a minute before the token ends, with the refresh token and no credentials, and keeps the person signed in past the first token's end", async () => {
    const server = renewalServer();
    await signIn(server);
    await secondsIn(530);
    expect(server.refreshes).toEqual([]);
    await secondsIn(545, 530);
    expect(server.refreshes).toEqual(["RT-1"]);
    expect(server.ends).toEqual([{ authorization: "Bearer AT-1", body: "{\"scope\":\"token\"}" }]);
    expect(server.ends[0]?.body).not.toContain("AT-1");
    await secondsIn(700, 545); // the first token ended at 600
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    expect(screen.queryByText(/Your session ends/)).not.toBeInTheDocument();
    await secondsIn(735, 700);
    expect(server.lastSafetyAuth()).toBe("Bearer AT-2"); // requests now carry the renewed token
  });

  it("uses the replacement refresh token the provider rotates in, each time", async () => {
    const server = renewalServer();
    await signIn(server);
    await secondsIn(1100);
    expect(server.refreshes).toEqual(["RT-1", "RT-2"]);
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  });

  it("keeps using the same refresh token when the provider does not rotate", async () => {
    const server = renewalServer(() => new Response(JSON.stringify({ access_token: "AT-X", token_type: "Bearer", expires_in: 600 }), { status: 200 }));
    await signIn(server);
    await secondsIn(1100);
    expect(server.refreshes).toEqual(["RT-1", "RT-1"]);
  });

  it("never writes either token to browser storage or the address bar", async () => {
    const server = renewalServer();
    await signIn(server);
    await secondsIn(600);
    const everything = JSON.stringify(sessionStorage) + JSON.stringify(localStorage) + document.cookie + window.location.href;
    expect(everything).not.toMatch(/RT-\d|AT-\d/);
  });

  it("when the provider refuses the refresh token, stops trying, warns, and ends the session when the token ends", async () => {
    const server = renewalServer(() => new Response("{}", { status: 400 }));
    await signIn(server);
    await secondsIn(545);
    expect(server.refreshes).toEqual(["RT-1"]);
    expect(screen.getByText("Your session ends in under a minute.")).toBeInTheDocument();
    await secondsIn(700, 545);
    expect(server.refreshes).toHaveLength(1); // not asked again
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  });

  it("retries a failure that may pass (no connection) and stays signed in once it does", async () => {
    const server = renewalServer((n) => (n === 1 ? "network" : issued(n)));
    await signIn(server);
    await secondsIn(545);
    expect(server.refreshes).toEqual(["RT-1"]);
    await secondsIn(562, 545); // 15 seconds later
    expect(server.refreshes).toEqual(["RT-1", "RT-1"]);
    await secondsIn(700, 562);
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  });

  it("stops renewing at the cap on a session, then warns and ends with the last token", async () => {
    const server = renewalServer();
    await signIn(server, { ...CFG, maxSessionMs: 15 * 60_000 });
    await secondsIn(545);
    expect(server.refreshes).toEqual(["RT-1"]); // inside the 15 minutes
    expect(screen.queryByText(/Your session ends/)).not.toBeInTheDocument();
    await secondsIn(1000, 545); // the next renewal would fall past 15 minutes, so it is not planned
    expect(server.refreshes).toHaveLength(1);
    expect(screen.getByText(/Your session ends in about \d+ minutes/)).toBeInTheDocument();
    await secondsIn(1200, 1000);
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  });

  it("stops at sign-out: no renewal happens afterwards", async () => {
    const server = renewalServer();
    await signIn(server);
    await act(async () => { await userEvent.click(screen.getByRole("button", { name: "Sign out" })); });
    await secondsIn(1500);
    expect(server.refreshes).toEqual([]);
  });

  it("ignores a renewal that answers after the person has signed out", async () => {
    let release: (r: Response) => void = () => undefined;
    const slow = new Promise<Response>((resolve) => (release = resolve));
    const server = renewalServer();
    const inner = server.fetch;
    const wrapped = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === CFG.tokenUrl && new URLSearchParams(String(init?.body)).get("grant_type") === "refresh_token") return slow;
      return inner(input, init);
    }) as unknown as typeof fetch;
    backFromProvider("?code=CODE-1&state=STATE-1");
    render(
      <SessionProvider fetchImpl={wrapped} oidc={SSO} devTokenSignIn={false}>
        <App />
      </SessionProvider>,
    );
    await screen.findByRole("table", { name: "Open referrals" });
    await secondsIn(545); // the renewal request is now waiting on the provider
    await act(async () => { await userEvent.click(screen.getByRole("button", { name: "Sign out" })); });
    await act(async () => { release(issued(1)); });
    await secondsIn(560, 545);
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument(); // the late token did not sign anyone back in
  });
});