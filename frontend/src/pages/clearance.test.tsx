import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const POST = "POST /api/v1/referrals/S-101/clinical-clearance";

function routes() {
  return {
    "GET /api/v1/referrals/S-101": { body: { ...DETAIL, state: "needs_clinical_review" } },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
  };
}

describe("clinical clearance", () => {
  it("records one of the four dispositions with the version just read", async () => {
    const m = mockFetch({ ...routes(), [POST]: { body: { ...DETAIL, state: "ready", version: 4 } } });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/A score cannot clear it/)).toBeInTheDocument();
    const options = within(screen.getByRole("combobox", { name: "Disposition" })).getAllByRole("option").map((o) => (o as HTMLOptionElement).value);
    expect(options).toEqual(["", "cleared", "hold_continued", "return_to_source", "close_referral"]);
    expect(screen.getByRole("button", { name: "Record clinical clearance" })).toBeDisabled();
    await user.selectOptions(screen.getByRole("combobox", { name: "Disposition" }), "cleared");
    await user.type(screen.getByLabelText(/Reviewer id/), "rev-1");
    await user.type(screen.getByLabelText(/Evidence reference/), "note-14");
    await user.type(screen.getByLabelText(/Why this disposition/), "orders agree");
    await user.click(screen.getByRole("button", { name: "Record clinical clearance" }));
    expect(await screen.findByText("Clinical clearance recorded: Cleared for scheduling.")).toBeInTheDocument();
    expect(m.calls.find((c) => c.url.endsWith("/clinical-clearance"))?.body).toEqual({
      disposition: "cleared",
      reviewer_id: "rev-1",
      evidence_ref: "note-14",
      rationale: "orders agree",
      expected_version: 3,
    });
    await expectNoA11yViolations();
  });

  it("shows a refusal and does not claim the referral changed", async () => {
    const m = mockFetch({ ...routes(), [POST]: err(403, "authorization_denied", "role not permitted") });
    const user = await signedInApp(m.fetch, HASH);
    await user.selectOptions(await screen.findByRole("combobox", { name: "Disposition" }), "close_referral");
    await user.type(screen.getByLabelText(/Reviewer id/), "rev-1");
    await user.type(screen.getByLabelText(/Evidence reference/), "note-14");
    await user.type(screen.getByLabelText(/Why this disposition/), "not this reviewer");
    await user.click(screen.getByRole("button", { name: "Record clinical clearance" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("role not permitted");
    expect(screen.queryByText(/Clinical clearance recorded/)).not.toBeInTheDocument();
  });

  it("disables clearance while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Record clinical clearance" });
    setOnline(false);
    expect(await screen.findByText(/clinical clearance cannot be recorded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record clinical clearance" })).toBeDisabled();
  });
});
