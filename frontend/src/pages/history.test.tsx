import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const HISTORY = "GET /api/v1/referrals/S-101/history";

function routes(items: unknown[]) {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
    [HISTORY]: { body: { items } },
  };
}

const change = {
  seq: 1,
  at: "2026-10-20T13:00:00+00:00",
  from_state: null,
  to_state: "ready",
  command: "place_hold",
  actor: "coord-1",
  rationale: "secret-rationale",
  evidence: { leak: "secret-evidence" },
};

describe("referral state history", () => {
  it("lists a change and leaves the written reason off the page", async () => {
    const m = mockFetch(routes([change]));
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/A written reason for a change is left off this list/)).toBeInTheDocument();
    expect(screen.getByText(/Opening the list leaves the referral as stored/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show state history" }));
    const table = await screen.findByRole("table", { name: "State history" });
    expect(within(table).getByRole("rowheader", { name: "1" })).toBeInTheDocument();
    expect(within(table).getByText("None recorded")).toBeInTheDocument();
    expect(within(table).getByText("ready")).toBeInTheDocument();
    expect(within(table).getByText("place_hold")).toBeInTheDocument();
    expect(within(table).getByText("coord-1")).toBeInTheDocument();
    expect(screen.queryByText(/secret-rationale/)).not.toBeInTheDocument();
    expect(screen.queryByText(/secret-evidence/)).not.toBeInTheDocument();
    expect(m.calls.some((c) => c.url === "/api/v1/referrals/S-101/history")).toBe(true);
    await expectNoA11yViolations();
  });

  it("says when no change is stored", async () => {
    const m = mockFetch(routes([]));
    const user = await signedInApp(m.fetch, HASH);
    await user.click(await screen.findByRole("button", { name: "Show state history" }));
    expect(await screen.findByText("No state change is stored for this referral.")).toBeInTheDocument();
  });

  it("does not read history while offline", async () => {
    const m = mockFetch(routes([change]));
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Show state history" });
    setOnline(false);
    expect(await screen.findByText(/State history cannot be read while this device is offline/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show state history" })).toBeDisabled();
    expect(m.calls.some((c) => c.url === "/api/v1/referrals/S-101/history")).toBe(false);
  });
});
