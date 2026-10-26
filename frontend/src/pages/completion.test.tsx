import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const POST = "POST /api/v1/referrals/S-101/completion";

function routes() {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
  };
}

describe("record completed care", () => {
  it("sends the version just read and is not a closure", async () => {
    const m = mockFetch({ ...routes(), [POST]: { body: { ...DETAIL, state: "completed", version: 4 } } });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/not the closure used for a decline/)).toBeInTheDocument();
    expect(screen.getByText(/only from scheduled/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record completed care" })).toBeDisabled();
    await user.type(screen.getByLabelText(/Encounter reference for completed care/), "enc-1");
    await user.type(screen.getByLabelText(/Authenticated evidence for completed care/), "sig-1");
    await user.type(screen.getByLabelText(/Why completed care is recorded/), "care was completed");
    await user.click(screen.getByRole("button", { name: "Record completed care" }));
    expect(await screen.findByText(/This was not a closure/)).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/referrals/S-101/completion");
    expect(sent?.body).toEqual({
      encounter_reference: "enc-1",
      authenticated_evidence: "sig-1",
      rationale: "care was completed",
      expected_version: 3,
    });
    await expectNoA11yViolations();
  });

  it("disables recording while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Record completed care" });
    setOnline(false);
    expect(await screen.findByText(/Completed care cannot be recorded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record completed care" })).toBeDisabled();
  });
});
