import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { vi } from "vitest";
import { App } from "../App";
import { SessionProvider } from "../state/session";

export type Handler = (init: RequestInit, url: string) => { status?: number; body: unknown };
export type Routes = Record<string, Handler | { status?: number; body: unknown }>;

export interface Call {
  method: string;
  url: string;
  headers: Record<string, string>;
  body: unknown;
}

/** Fake `fetch` keyed by "METHOD /path". Unknown routes fail the test loudly. */
export function mockFetch(routes: Routes) {
  const calls: Call[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input);
    const method = (init.method ?? "GET").toUpperCase();
    const headers = Object.fromEntries(Object.entries((init.headers ?? {}) as Record<string, string>));
    calls.push({ method, url, headers, body: init.body ? JSON.parse(String(init.body)) : undefined });
    const route = routes[`${method} ${url}`];
    // Sign-out tells the API to end the access token. Tests that do not care get a quiet 204.
    if (!route && method === "POST" && url === "/api/v1/session/end") return new Response(null, { status: 204 });
    if (!route) throw new Error(`unexpected request: ${method} ${url}`);
    const r = typeof route === "function" ? route(init, url) : route;
    return new Response(JSON.stringify(r.body), { status: r.status ?? 200, headers: { "content-type": "application/json" } });
  });
  return { fetch: fn as unknown as typeof fetch, calls };
}

export function err(status: number, code: string, message = code) {
  return { status, body: { error: { code, message, details: {}, requestId: "req-test" } } };
}

export async function signedInApp(fetchImpl: typeof fetch, hash = "#/") {
  window.location.hash = hash;
  const user = userEvent.setup();
  render(
    <SessionProvider fetchImpl={fetchImpl}>
      <App />
    </SessionProvider>,
  );
  await user.type(screen.getByLabelText("Access token"), "test-token");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  return user;
}

export async function expectNoA11yViolations(root: Element = document.body) {
  const results = await axe.run(root, { rules: { "color-contrast": { enabled: false } } }); // jsdom cannot compute colors
  expect(results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

export function setOnline(online: boolean) {
  vi.spyOn(window.navigator, "onLine", "get").mockReturnValue(online);
  window.dispatchEvent(new Event(online ? "online" : "offline"));
}

export const WORKSPACE = {
  summary: { counts_by_state: { ready: 2 }, denominator: 2, window: "all open referrals", stale_holds: [] },
  queue: [
    { id: "S-101", service: "skilled_visit", state: "ready", service_priority: 1, waiting_days: 6, next_action: "Review feasible slots and propose a visit", hold_reason: null, why_blocked: undefined },
    { id: "S-106", service: "skilled_visit", state: "validation_pending", service_priority: 2, waiting_days: 8, next_action: "Complete required verifications", hold_reason: null,
      why_blocked: { missing: ["eligibility", "supporting_data"], expired: [], hold_reason: null } },
  ],
  page: { limit: 50, returned: 2, total_open: 2, next_cursor: null },
  queue_order: "assigned service priority, then waiting age",
  as_of: "2026-10-19T14:00:00+00:00",
};

export const DETAIL = {
  id: "S-101", service: "skilled_visit", state: "ready", service_priority: 1, waiting_days: 6, next_action: "Review feasible slots and propose a visit",
  hold_reason: null, region: "north", language: "en", version: 3,
  readiness: { ready: true, missing: [], expired: [], next_expiry: null },
};

export const SLOTS = {
  referral_id: "S-101", referral_version: 3, ready: true, blocked_reasons: [], explanation: [],
  slots: [{ clinician_id: "C-1", start: "2026-10-20T13:00:00+00:00", end: "2026-10-20T14:00:00+00:00", interpreter_pool: null }],
};

export const BOOKED = {
  appointment: { id: "A-1", state: "reservation_pending", display_state: "reserved (pending source confirmation)" },
  message: "Pending external reservation; not confirmed until the authoritative scheduler acknowledges.",
};

export const SCORE = {
  score_id: "scr-1", probability: 0.31, above_operating_point: true, model_version: "booking-logreg-757ccf81", feature_version: "booking-features-v1",
  inputs: { lead_days: 3, prior_missed: 1 }, computed_at: "2026-10-19T14:00:00+00:00", expires_at: "2026-10-20T12:00:00+00:00", demo_only: true,
  caveats: ["Support-planning aid only. It is not a clinical risk assessment and is not a diagnosis."],
};
