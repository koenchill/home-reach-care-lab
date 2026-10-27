import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const POST = "POST /api/v1/schedule-proposals";

function routes() {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
  };
}

const ISSUED = {
  referral_id: "S-101",
  referral_version: 3,
  label: "proposals, not reservations",
  ready: true,
  slots: [
    {
      clinician_id: "C-1",
      start: "2026-10-20T13:00:00+00:00",
      end: "2026-10-20T14:00:00+00:00",
      interpreter_pool: null,
      proposal_id: "prop-abc",
      expected_referral_version: 3,
    },
  ],
  blocked_reasons: [],
  explanation: [],
};

describe("issue schedule proposals", () => {
  it("issues proposals and does not book", async () => {
    const m = mockFetch({ ...routes(), [POST]: { body: ISSUED } });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/does not reserve a time/)).toBeInTheDocument();
    expect(screen.getByText(/does not confirm a visit/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Issue proposals" }));
    const table = await screen.findByRole("table", { name: "Schedule proposals" });
    expect(within(table).getByRole("rowheader", { name: "prop-abc" })).toBeInTheDocument();
    expect(screen.getByText(/not confirmed visits/)).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/schedule-proposals");
    expect(sent?.body).toEqual({ referral_id: "S-101" });
    expect(m.calls.some((c) => c.url === "/api/v1/appointments")).toBe(false);
    await expectNoA11yViolations();
  });

  it("shows the service's refusal and does not list a proposal", async () => {
    const m = mockFetch({ ...routes(), [POST]: err(403, "forbidden", "not allowed to issue proposals") });
    const user = await signedInApp(m.fetch, HASH);
    await user.click(await screen.findByRole("button", { name: "Issue proposals" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("not allowed to issue proposals");
    expect(screen.queryByRole("rowheader", { name: "prop-abc" })).not.toBeInTheDocument();
  });

  it("disables issuing while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Issue proposals" });
    setOnline(false);
    expect(await screen.findByText(/A schedule proposal cannot be issued/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Issue proposals" })).toBeDisabled();
  });
});
