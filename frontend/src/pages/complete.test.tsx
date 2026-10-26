import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/complete-visit";
const GET = "GET /api/v1/appointments/A-9";
const POST = "POST /api/v1/visits/A-9/complete";

const pending = {
  id: "A-9",
  referral_id: "S-101",
  clinician_id: "C-1",
  start: "2026-10-20T13:00:00+00:00",
  state: "documentation_pending",
  display_state: "documentation_pending",
  version: 4,
};

describe("record visit documentation", () => {
  it("sends the version just read and does not close the referral", async () => {
    const m = mockFetch({
      [GET]: { body: pending },
      [POST]: { body: { ...pending, state: "completed", display_state: "completed", version: 5 } },
    });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/does not close the referral/)).toBeInTheDocument();
    expect(screen.getByText(/only from documentation pending/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record documentation" })).toBeDisabled();
    await user.type(screen.getByLabelText("Appointment id"), "A-9");
    await user.click(screen.getByRole("button", { name: "Show this appointment" }));
    expect(await screen.findByText(/Appointment state documentation_pending, version 4, referral S-101/)).toBeInTheDocument();
    await user.type(screen.getByLabelText(/Encounter reference/), "enc-1");
    await user.type(screen.getByLabelText(/Authenticated evidence/), "sig-1");
    await user.type(screen.getByLabelText(/Why this documentation is recorded/), "authenticated note");
    await user.click(screen.getByRole("button", { name: "Record documentation" }));
    expect(await screen.findByText(/The referral is not closed/)).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/visits/A-9/complete");
    expect(sent?.body).toEqual({
      encounter_reference: "enc-1",
      authenticated_evidence: "sig-1",
      rationale: "authenticated note",
      expected_version: 4,
    });
    expect(screen.queryByText(/^The referral is closed/)).not.toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("does not send a blank encounter reference", async () => {
    const m = mockFetch({ [GET]: { body: pending } });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText("Appointment id"), "A-9");
    await user.click(screen.getByRole("button", { name: "Show this appointment" }));
    await screen.findByText(/version 4/);
    await user.type(screen.getByLabelText(/Encounter reference/), "   ");
    await user.type(screen.getByLabelText(/Authenticated evidence/), "sig-1");
    await user.type(screen.getByLabelText(/Why this documentation is recorded/), "authenticated note");
    expect(screen.getByRole("button", { name: "Record documentation" })).toBeDisabled();
    expect(m.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("shows the service's refusal when the visit is not waiting for documentation", async () => {
    const m = mockFetch({
      [GET]: { body: pending },
      [POST]: err(409, "illegal_transition", "appointment is not documentation pending"),
    });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText("Appointment id"), "A-9");
    await user.click(screen.getByRole("button", { name: "Show this appointment" }));
    await screen.findByText(/version 4/);
    await user.type(screen.getByLabelText(/Encounter reference/), "enc-1");
    await user.type(screen.getByLabelText(/Authenticated evidence/), "sig-1");
    await user.type(screen.getByLabelText(/Why this documentation is recorded/), "authenticated note");
    await user.click(screen.getByRole("button", { name: "Record documentation" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("appointment is not documentation pending");
    expect(screen.queryByText(/The referral is not closed/)).not.toBeInTheDocument();
  });

  it("disables recording while offline", async () => {
    const m = mockFetch({ [GET]: { body: pending } });
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Show this appointment" });
    setOnline(false);
    expect(await screen.findByText(/Visit documentation cannot be recorded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record documentation" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Show this appointment" })).toBeDisabled();
  });
});
