import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const LIST = "GET /api/v1/referrals/S-101/appointments";

function routes(items: unknown[]) {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
    [LIST]: { body: { items } },
  };
}

const pending = {
  id: "A-9",
  referral_id: "S-101",
  clinician_id: "C-1",
  start: "2026-10-20T13:00:00+00:00",
  state: "reservation_pending",
  display_state: "reserved (pending source confirmation)",
  version: 1,
  support_score: 0.42,
};

describe("appointments on a referral", () => {
  it("shows a pending reservation as reserved and does not show a score", async () => {
    const m = mockFetch(routes([pending]));
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/A pending reservation is not a confirmed visit/)).toBeInTheDocument();
    expect(screen.getByText(/This list does not show a score/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show appointments" }));
    const table = await screen.findByRole("table", { name: "Appointments on this referral" });
    expect(within(table).getByRole("rowheader", { name: "A-9" })).toBeInTheDocument();
    expect(within(table).getByText("reserved (pending source confirmation)")).toBeInTheDocument();
    expect(screen.queryByText(/0\.42/)).not.toBeInTheDocument();
    expect(m.calls.some((c) => c.url === "/api/v1/referrals/S-101/appointments")).toBe(true);
    await expectNoA11yViolations();
  });

  it("says when none are stored", async () => {
    const m = mockFetch(routes([]));
    const user = await signedInApp(m.fetch, HASH);
    await user.click(await screen.findByRole("button", { name: "Show appointments" }));
    expect(await screen.findByText("No appointment is stored for this referral.")).toBeInTheDocument();
  });

  it("does not list them while offline", async () => {
    const m = mockFetch(routes([pending]));
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Show appointments" });
    setOnline(false);
    expect(await screen.findByText(/cannot be listed while this device is offline/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show appointments" })).toBeDisabled();
    expect(m.calls.some((c) => c.url === "/api/v1/referrals/S-101/appointments")).toBe(false);
  });
});
