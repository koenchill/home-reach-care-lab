import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const GET = "GET /api/v1/appointments/appt-1";
const POST = "POST /api/v1/visits/appt-1/service-incomplete";

const APPT = {
  id: "appt-1",
  referral_id: "S-101",
  clinician_id: "C-1",
  start: "2026-10-27T15:00:00Z",
  state: "documentation_pending",
  display_state: "documentation_pending",
  version: 4,
};

function routes() {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
    [GET]: { body: APPT },
  };
}

describe("record an incomplete service", () => {
  it("sends the version just read and does not record completed care", async () => {
    const m = mockFetch({
      ...routes(),
      [POST]: { body: { ...APPT, state: "service_incomplete", display_state: "service_incomplete", version: 5 } },
    });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/This is not a no-show/)).toBeInTheDocument();
    expect(screen.getByText(/only from documentation pending/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record an incomplete service" })).toBeDisabled();
    await user.type(screen.getByLabelText("Visit with an incomplete service"), "appt-1");
    await user.click(screen.getByRole("button", { name: "Find this incomplete visit" }));
    await user.type(screen.getByLabelText(/Why the service was not completed/), "care could not be finished");
    await user.type(screen.getByLabelText("Why this is recorded (1 to 500 characters)"), "the visit happened");
    await user.click(screen.getByRole("button", { name: "Record an incomplete service" }));
    expect(await screen.findByText(/Incomplete service recorded/)).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/visits/appt-1/service-incomplete");
    expect(sent?.body).toEqual({ reason: "care could not be finished", rationale: "the visit happened", expected_version: 4 });
    await expectNoA11yViolations();
  });

  it("disables recording while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Record an incomplete service" });
    setOnline(false);
    expect(await screen.findByText(/An incomplete service cannot be recorded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record an incomplete service" })).toBeDisabled();
  });
});
