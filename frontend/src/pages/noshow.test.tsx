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
const POST = "POST /api/v1/visits/appt-1/no-show";

const APPT = {
  id: "appt-1",
  referral_id: "S-101",
  clinician_id: "C-1",
  start: "2026-10-27T15:00:00Z",
  state: "source_confirmed",
  display_state: "confirmed",
  version: 7,
};

function routes() {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
    [GET]: { body: APPT },
  };
}

describe("record a no-show", () => {
  it("sends the version just read and does not record completed care", async () => {
    const m = mockFetch({ ...routes(), [POST]: { body: { ...APPT, state: "no_show", display_state: "no_show", version: 8 } } });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/the patient was not present/)).toBeInTheDocument();
    expect(screen.getByText(/completed care is not recorded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record a no-show" })).toBeDisabled();
    await user.type(screen.getByLabelText("Visit that was missed"), "appt-1");
    await user.click(screen.getByRole("button", { name: "Find this visit" }));
    await user.type(screen.getByLabelText(/Attempt log/), "called twice, no answer");
    await user.type(screen.getByLabelText(/Why this no-show is recorded/), "patient was not present");
    await user.click(screen.getByRole("button", { name: "Record a no-show" }));
    expect(await screen.findByText(/completed care was not recorded/)).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/visits/appt-1/no-show");
    expect(sent?.body).toEqual({
      attempt_log: "called twice, no answer",
      rationale: "patient was not present",
      expected_version: 7,
    });
    const reads = m.calls.filter((c) => c.method === "GET" && c.url === "/api/v1/referrals/S-101");
    expect(reads.length).toBe(2); // the referral may be ready again, with a new version
    await expectNoA11yViolations();
  });

  it("shows the service's refusal", async () => {
    const m = mockFetch({ ...routes(), [POST]: err(409, "illegal_transition", "appointment is not confirmed") });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText("Visit that was missed"), "appt-1");
    await user.click(screen.getByRole("button", { name: "Find this visit" }));
    await user.type(screen.getByLabelText(/Attempt log/), "called twice, no answer");
    await user.type(screen.getByLabelText(/Why this no-show is recorded/), "patient was not present");
    await user.click(screen.getByRole("button", { name: "Record a no-show" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("appointment is not confirmed");
    expect(screen.queryByText(/completed care was not recorded/)).not.toBeInTheDocument();
  });

  it("disables the no-show while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Record a no-show" });
    setOnline(false);
    expect(await screen.findByText(/A no-show cannot be recorded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record a no-show" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Find this visit" })).toBeDisabled();
  });
});
