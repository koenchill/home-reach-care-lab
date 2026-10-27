import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-107";
const POST = "POST /api/v1/referrals/S-107/resume";

function routes() {
  return {
    "GET /api/v1/referrals/S-107": { body: { ...DETAIL, id: "S-107", state: "on_hold", hold_reason: "awaiting callback" } },
    "GET /api/v1/referrals/S-107/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-107/support-score": err(404, "score_unavailable"),
  };
}

describe("resume a scheduling hold", () => {
  it("lifts the hold with the version just read, and does not call the referral ready", async () => {
    const m = mockFetch({
      ...routes(),
      [POST]: { body: { ...DETAIL, id: "S-107", state: "validation_pending", hold_reason: null, version: 4 } },
    });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/returns to validation pending/)).toBeInTheDocument();
    expect(screen.getByText(/not a release of a legal hold/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Lift scheduling hold" })).toBeDisabled();
    await user.type(screen.getByLabelText(/Why the hold is lifted/), "callback received");
    await user.type(screen.getByLabelText(/Why this change is recorded/), "the household is ready to schedule");
    await user.click(screen.getByRole("button", { name: "Lift scheduling hold" }));
    expect(await screen.findByText(/The referral is in validation pending/)).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/referrals/S-107/resume");
    expect(sent?.body).toEqual({
      resume_reason: "callback received",
      rationale: "the household is ready to schedule",
      expected_version: 3,
    });
    await expectNoA11yViolations();
  });

  it("does not send a blank reason", async () => {
    const m = mockFetch(routes());
    const user = await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Lift scheduling hold" });
    await user.type(screen.getByLabelText(/Why the hold is lifted/), "   ");
    await user.type(screen.getByLabelText(/Why this change is recorded/), "   ");
    expect(screen.getByRole("button", { name: "Lift scheduling hold" })).toBeDisabled();
    expect(m.calls.some((c) => c.method === "POST" && c.url.endsWith("/resume"))).toBe(false);
  });

  it("shows the service's refusal when the referral is not on hold", async () => {
    const m = mockFetch({ ...routes(), [POST]: err(409, "illegal_transition", "referral is not on hold") });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText(/Why the hold is lifted/), "callback received");
    await user.type(screen.getByLabelText(/Why this change is recorded/), "the household is ready to schedule");
    await user.click(await screen.findByRole("button", { name: "Lift scheduling hold" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("referral is not on hold");
    expect(screen.queryByText(/The referral is in validation pending/)).not.toBeInTheDocument();
  });

  it("disables the lift while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Lift scheduling hold" });
    setOnline(false);
    expect(await screen.findByText(/A scheduling hold cannot be lifted/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Lift scheduling hold" })).toBeDisabled();
  });
});
