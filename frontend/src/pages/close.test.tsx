import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const POST = "POST /api/v1/referrals/S-101/close";

function routes() {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
  };
}

describe("close a referral", () => {
  it("closes with the version just read, and says a score cannot close it", async () => {
    const m = mockFetch({ ...routes(), [POST]: { body: { ...DETAIL, state: "closed", version: 4 } } });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/A score cannot close a referral/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Close referral" })).toBeDisabled();
    await user.type(screen.getByLabelText(/Reason the referral is closed/), "order withdrawn by source");
    await user.type(screen.getByLabelText(/Why it is closed/), "confirmed with source");
    await user.click(screen.getByRole("button", { name: "Close referral" }));
    expect(await screen.findByText("Referral closed.")).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/referrals/S-101/close");
    expect(sent?.body).toEqual({
      closure_reason: "order withdrawn by source",
      rationale: "confirmed with source",
      expected_version: 3,
    });
    await expectNoA11yViolations();
  });

  it("does not send a blank reason", async () => {
    const m = mockFetch(routes());
    const user = await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Close referral" });
    await user.type(screen.getByLabelText(/Why it is closed/), "   ");
    await user.type(screen.getByLabelText(/Reason the referral is closed/), "   ");
    expect(screen.getByRole("button", { name: "Close referral" })).toBeDisabled();
    expect(m.calls.some((c) => c.method === "POST" && c.url.endsWith("/close"))).toBe(false);
  });

  it("shows the service's refusal when an appointment is still open", async () => {
    const m = mockFetch({
      ...routes(),
      [POST]: err(409, "illegal_transition", "an active or unresolved appointment exists; cancel or resolve it before closing the referral"),
    });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText(/Reason the referral is closed/), "order withdrawn by source");
    await user.type(screen.getByLabelText(/Why it is closed/), "confirmed with source");
    await user.click(await screen.findByRole("button", { name: "Close referral" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("an active or unresolved appointment exists");
    expect(screen.queryByText("Referral closed.")).not.toBeInTheDocument();
  });

  it("disables closing while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Close referral" });
    setOnline(false);
    expect(await screen.findByText(/A referral cannot be closed/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Close referral" })).toBeDisabled();
  });
});
