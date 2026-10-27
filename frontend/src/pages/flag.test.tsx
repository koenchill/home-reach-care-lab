import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const POST = "POST /api/v1/referrals/S-101/clinical-review";

function routes() {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
  };
}

describe("request a clinical review", () => {
  it("sends the version just read and does not describe the request as a clearance or a closure", async () => {
    const m = mockFetch({
      ...routes(),
      [POST]: { body: { ...DETAIL, state: "needs_clinical_review", version: 4 } },
    });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/does not clear the review/)).toBeInTheDocument();
    expect(screen.getByText(/does not clear the review and it does not close the referral/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Request clinical review" })).toBeDisabled();
    await user.type(screen.getByLabelText(/What prompted the review/), "order needs a clinician");
    await user.type(screen.getByLabelText(/Why this request is recorded/), "the order is outside the usual service");
    await user.click(screen.getByRole("button", { name: "Request clinical review" }));
    expect(await screen.findByText(/The referral now needs clinical review/)).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/referrals/S-101/clinical-review");
    expect(sent?.body).toEqual({
      trigger: "order needs a clinician",
      rationale: "the order is outside the usual service",
      expected_version: 3,
    });
    await expectNoA11yViolations();
  });

  it("does not send a blank prompt", async () => {
    const m = mockFetch(routes());
    const user = await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Request clinical review" });
    await user.type(screen.getByLabelText(/What prompted the review/), "   ");
    await user.type(screen.getByLabelText(/Why this request is recorded/), "   ");
    expect(screen.getByRole("button", { name: "Request clinical review" })).toBeDisabled();
    expect(m.calls.some((c) => c.method === "POST" && c.url.endsWith("/clinical-review"))).toBe(false);
  });

  it("shows the service's refusal when the state cannot be flagged", async () => {
    const m = mockFetch({ ...routes(), [POST]: err(409, "illegal_transition", "referral is on hold") });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText(/What prompted the review/), "order needs a clinician");
    await user.type(screen.getByLabelText(/Why this request is recorded/), "the order is outside the usual service");
    await user.click(await screen.findByRole("button", { name: "Request clinical review" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("referral is on hold");
    expect(screen.queryByText(/The referral now needs clinical review/)).not.toBeInTheDocument();
  });

  it("disables the request while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Request clinical review" });
    setOnline(false);
    expect(await screen.findByText(/A clinical review cannot be requested/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Request clinical review" })).toBeDisabled();
  });
});
