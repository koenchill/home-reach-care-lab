import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const GET = "GET /api/v1/appointments/appt-1";
const POST = "POST /api/v1/appointments/appt-1/cancel";
const MESSAGE = "Cancellation recorded; capacity is released only after source reconciliation.";

const APPT = {
  id: "appt-1",
  referral_id: "S-101",
  clinician_id: "clin-9",
  start: "2026-10-27T15:00:00Z",
  state: "source_confirmed",
  display_state: "confirmed",
  version: 7,
};

function routes(appointment: Record<string, unknown> = APPT) {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
    [GET]: { body: appointment },
  };
}

async function lookUp(user: Awaited<ReturnType<typeof signedInApp>>) {
  await user.type(await screen.findByLabelText(/Appointment id/), "appt-1");
  await user.click(screen.getByRole("button", { name: "Look up appointment" }));
}

describe("cancel an appointment", () => {
  it("cancels only after the appointment is loaded for this referral, using that version", async () => {
    const m = mockFetch({ ...routes(), [POST]: { body: { appointment: APPT, message: MESSAGE } } });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/The service's reply says when capacity is released/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel appointment" })).not.toBeInTheDocument();
    await lookUp(user);
    expect(await screen.findByText("confirmed")).toBeInTheDocument();
    const options = within(screen.getByRole("combobox", { name: "Category" })).getAllByRole("option").map((o) => (o as HTMLOptionElement).value);
    expect(options).toEqual(["", "patient", "operational", "provider"]);
    expect(screen.getByRole("button", { name: "Cancel appointment" })).toBeDisabled();
    await user.selectOptions(screen.getByRole("combobox", { name: "Category" }), "patient");
    await user.type(screen.getByLabelText(/Why it is cancelled/), "patient asked");
    await user.click(screen.getByRole("button", { name: "Cancel appointment" }));
    expect(await screen.findByText(MESSAGE)).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/appointments/appt-1/cancel");
    expect(sent?.body).toEqual({ category: "patient", rationale: "patient asked", expected_version: 7 });
    expect(sent?.headers["idempotency-key"]).toMatch(/^ui-[0-9a-f]{32}$/);
    await expectNoA11yViolations();
  });

  it("does not offer cancel when the appointment belongs to another referral", async () => {
    const m = mockFetch(routes({ ...APPT, referral_id: "S-202" }));
    const user = await signedInApp(m.fetch, HASH);
    await lookUp(user);
    expect(await screen.findByText(/belongs to a different referral/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel appointment" })).not.toBeInTheDocument();
    expect(m.calls.some((c) => c.url.endsWith("/cancel"))).toBe(false);
  });

  it("does not send a blank rationale", async () => {
    const m = mockFetch(routes());
    const user = await signedInApp(m.fetch, HASH);
    await lookUp(user);
    await user.selectOptions(await screen.findByRole("combobox", { name: "Category" }), "operational");
    await user.type(screen.getByLabelText(/Why it is cancelled/), "   ");
    expect(screen.getByRole("button", { name: "Cancel appointment" })).toBeDisabled();
    expect(m.calls.some((c) => c.url.endsWith("/cancel"))).toBe(false);
  });

  it("shows the service's refusal and does not claim the appointment was cancelled", async () => {
    const m = mockFetch({ ...routes(), [POST]: err(403, "authorization_denied", "role not permitted") });
    const user = await signedInApp(m.fetch, HASH);
    await lookUp(user);
    await user.selectOptions(await screen.findByRole("combobox", { name: "Category" }), "provider");
    await user.type(screen.getByLabelText(/Why it is cancelled/), "clinician out");
    await user.click(screen.getByRole("button", { name: "Cancel appointment" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("role not permitted");
    expect(screen.queryByText(MESSAGE)).not.toBeInTheDocument();
    expect(screen.queryByText("Appointment cancelled.")).not.toBeInTheDocument();
  });

  it("disables lookup and cancel while offline", async () => {
    const m = mockFetch(routes());
    const user = await signedInApp(m.fetch, HASH);
    await lookUp(user);
    await screen.findByRole("button", { name: "Cancel appointment" });
    setOnline(false);
    expect(await screen.findByText(/An appointment cannot be cancelled/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Look up appointment" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel appointment" })).toBeDisabled();
  });
});
