import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const POST = "POST /api/v1/referrals/S-101/holds";

function routes() {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
  };
}

describe("scheduling hold", () => {
  it("places a hold with the version just read, and does not call it a legal hold", async () => {
    const m = mockFetch({ ...routes(), [POST]: { status: 201, body: { ...DETAIL, state: "on_hold", hold_reason: "awaiting callback", version: 4 } } });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/not a legal hold/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Place scheduling hold" })).toBeDisabled();
    await user.type(screen.getByLabelText(/Reason the referral is held/), "awaiting callback");
    await user.type(screen.getByLabelText(/Why it is held/), "the household asked to wait");
    await user.click(screen.getByRole("button", { name: "Place scheduling hold" }));
    expect(await screen.findByText("Scheduling hold placed.")).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/referrals/S-101/holds");
    expect(sent?.body).toEqual({ hold_reason: "awaiting callback", rationale: "the household asked to wait", expected_version: 3 });
    await expectNoA11yViolations();
  });

  it("does not send a blank reason", async () => {
    const m = mockFetch(routes());
    const user = await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Place scheduling hold" });
    await user.type(screen.getByLabelText(/Why it is held/), "   ");
    await user.type(screen.getByLabelText(/Reason the referral is held/), "   ");
    expect(screen.getByRole("button", { name: "Place scheduling hold" })).toBeDisabled();
    expect(m.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("shows the service's refusal when the state cannot be held", async () => {
    const m = mockFetch({ ...routes(), [POST]: err(409, "illegal_transition", "referral is closed") });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText(/Reason the referral is held/), "awaiting callback");
    await user.type(screen.getByLabelText(/Why it is held/), "the household asked to wait");
    await user.click(await screen.findByRole("button", { name: "Place scheduling hold" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("referral is closed");
    expect(screen.queryByText("Scheduling hold placed.")).not.toBeInTheDocument();
  });

  it("disables the hold while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Place scheduling hold" });
    setOnline(false);
    expect(await screen.findByText(/cannot be placed/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Place scheduling hold" })).toBeDisabled();
  });
});
