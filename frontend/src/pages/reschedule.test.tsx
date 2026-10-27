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
const POST = "POST /api/v1/appointments/appt-1/reschedule";

const APPT = {
  id: "appt-1",
  referral_id: "S-101",
  clinician_id: "C-1",
  start: "2026-10-27T15:00:00Z",
  state: "source_confirmed",
  display_state: "confirmed",
  version: 7,
};

const REPLACEMENT = {
  id: "appt-2",
  referral_id: "S-101",
  clinician_id: "C-2",
  start: "2026-10-20T13:00:00+00:00",
  state: "reservation_pending",
  display_state: "reserved (pending source confirmation)",
  version: 1,
};

function routes() {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
    [GET]: { body: APPT },
  };
}

describe("reschedule a confirmed visit", () => {
  it("sends the versions just read and does not close the referral", async () => {
    const m = mockFetch({
      ...routes(),
      [POST]: { body: { appointment: { ...APPT, state: "rescheduled", version: 8 }, replacement: REPLACEMENT, message: "pending" } },
    });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/The referral stays scheduled/)).toBeInTheDocument();
    expect(screen.getByText(/does not record completed care/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reschedule this visit" })).toBeDisabled();
    await user.type(screen.getByLabelText("Confirmed visit to replace"), "appt-1");
    await user.click(screen.getByRole("button", { name: "Find the visit to reschedule" }));
    await user.type(screen.getByLabelText(/Replacement clinician/), "C-2");
    await user.type(screen.getByLabelText(/Replacement start/), "2026-10-20T13:00:00+00:00");
    await user.type(screen.getByLabelText(/Why this visit is rescheduled/), "patient asked for another day");
    await user.click(screen.getByRole("button", { name: "Reschedule this visit" }));
    expect(await screen.findByText(/appt-2 is a pending reservation/)).toBeInTheDocument();
    expect(screen.getByText(/referral was not closed/)).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/appointments/appt-1/reschedule");
    expect(sent?.body).toEqual({
      clinician_id: "C-2",
      start: "2026-10-20T13:00:00+00:00",
      rationale: "patient asked for another day",
      expected_version: 7,
      expected_referral_version: 3,
    });
    expect(sent?.headers["idempotency-key"]).toEqual(expect.any(String));
    await expectNoA11yViolations();
  });

  it("shows the service's refusal", async () => {
    const m = mockFetch({ ...routes(), [POST]: err(409, "illegal_transition", "appointment is not confirmed") });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText("Confirmed visit to replace"), "appt-1");
    await user.click(screen.getByRole("button", { name: "Find the visit to reschedule" }));
    await user.type(screen.getByLabelText(/Replacement clinician/), "C-2");
    await user.type(screen.getByLabelText(/Replacement start/), "2026-10-20T13:00:00+00:00");
    await user.type(screen.getByLabelText(/Why this visit is rescheduled/), "patient asked for another day");
    await user.click(screen.getByRole("button", { name: "Reschedule this visit" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("appointment is not confirmed");
    expect(screen.queryByText(/The previous visit is rescheduled/)).not.toBeInTheDocument();
  });

  it("disables reschedule while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Reschedule this visit" });
    setOnline(false);
    expect(await screen.findByText(/cannot be rescheduled/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reschedule this visit" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Find the visit to reschedule" })).toBeDisabled();
  });
});
