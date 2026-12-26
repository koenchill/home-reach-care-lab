import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReconciliationReport } from "../api/types";
import { formatDateTime } from "../components/format";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const REPORT = "GET /api/v1/reconciliation/report";
const HASH = "#/reconciliation";

function report(over: Partial<ReconciliationReport> = {}): { body: ReconciliationReport } {
  return {
    body: {
      as_of: "2026-10-26T14:00:00+00:00",
      inbound_events_by_status: { applied: 4, quarantined: 1 },
      inbound_denominator: 5,
      referral_discrepancies: { created_at_source_missing_locally: ["src-9"], local_without_source_event: [] },
      outbox_by_status: { dead: 1, sent: 3 },
      dead_letter_count: 1,
      appointments_by_state: { source_confirmed: 2, unresolved: 1 },
      unresolved: [{ appointment_id: "appt-1", age_hours: 50.5, sla_breached: true, latest_finding: "timeout" }],
      awaiting_source_release: [
        { appointment_id: "appt-2", start: "2026-10-27T15:00:00+00:00", state: "cancelled_patient", needs_person: true, latest_finding: "remote_found" },
      ],
      identity_reviews_pending: 2,
      note: "unresolved appointments hold capacity and are excluded from completed-care reporting",
      ...over,
    },
  };
}

describe("reconciliation report", () => {
  it("shows the counts the API returns and does not change anything, and is accessible", async () => {
    const m = mockFetch({ [REPORT]: report() });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("heading", { name: "Reconciliation" })).toBeInTheDocument();
    expect(screen.getByText(`As of ${formatDateTime("2026-10-26T14:00:00+00:00")}.`)).toBeInTheDocument();
    expect(screen.getByText("unresolved appointments hold capacity and are excluded from completed-care reporting")).toBeInTheDocument();
    expect(screen.getByText("Inbound events counted: 5.")).toBeInTheDocument();
    expect(screen.getByText("Dead letter: 1.")).toBeInTheDocument();
    const inbound = screen.getByRole("table", { name: "Inbound events" });
    expect(within(inbound).getByRole("rowheader", { name: "applied" })).toBeInTheDocument();
    expect(within(inbound).getByRole("rowheader", { name: "quarantined" })).toBeInTheDocument();
    expect(screen.getByRole("listitem")).toHaveTextContent("src-9");
    const unresolved = screen.getByRole("table", { name: "Unresolved appointments" });
    const row = within(unresolved).getByRole("rowheader", { name: "appt-1" }).closest("tr");
    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText("50.5")).toBeInTheDocument();
    expect(within(row as HTMLElement).getByText("Yes")).toBeInTheDocument();
    expect(within(row as HTMLElement).getByText("timeout")).toBeInTheDocument();
    const held = screen.getByRole("table", { name: "Cancelled visits still held at the source" });
    const heldRow = within(held).getByRole("rowheader", { name: "appt-2" }).closest("tr") as HTMLElement;
    expect(within(heldRow).getByText("cancelled_patient")).toBeInTheDocument();
    expect(within(heldRow).getByText("Yes")).toBeInTheDocument();
    expect(within(heldRow).getByText("remote_found")).toBeInTheDocument();
    expect(screen.getByText("2 pending.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open identity reviews" })).toHaveAttribute("href", "#/identity-reviews");
    expect(screen.getByRole("link", { name: "Reconciliation" })).toHaveAttribute("href", "#/reconciliation");
    expect(screen.getByRole("button", { name: "Record this resolution" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Record this outcome" })).toBeDisabled();
    expect(screen.getByText(/does not edit an event/)).toBeInTheDocument();
    expect(screen.getByText(/A score cannot write it/)).toBeInTheDocument();
    expect(m.calls.filter((c) => c.method !== "GET")).toEqual([]);
    await expectNoA11yViolations();
  });

  it("says when the two referral lists match and nothing is unresolved", async () => {
    const m = mockFetch({
      [REPORT]: report({
        inbound_events_by_status: {},
        inbound_denominator: 0,
        referral_discrepancies: { created_at_source_missing_locally: [], local_without_source_event: [] },
        outbox_by_status: {},
        dead_letter_count: 0,
        appointments_by_state: {},
        unresolved: [],
        awaiting_source_release: [],
        identity_reviews_pending: 0,
      }),
    });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByText("There are no unresolved appointments.")).toBeInTheDocument();
    expect(screen.getByText("No cancelled visit is still held at the source.")).toBeInTheDocument();
    expect(screen.getByText("Dead letter: 0.")).toBeInTheDocument();
    expect(screen.getByText("0 pending.")).toBeInTheDocument();
    expect(screen.queryByRole("listitem")).not.toBeInTheDocument();
    expect(screen.getAllByText("None").length).toBeGreaterThan(0);
  });

  it("records a resolution with the version just read and shows the service's reply", async () => {
    const m = mockFetch({
      [REPORT]: report(),
      "GET /api/v1/appointments/appt-1": { body: { id: "appt-1", referral_id: "S-101", clinician_id: "C-1", start: "2026-10-27T15:00:00Z", state: "unresolved", display_state: "unresolved", version: 4 } },
      "POST /api/v1/appointments/appt-1/resolve": { body: { appointment: { id: "appt-1", state: "cancelled_operational", version: 5 }, referral_reopened: true, message: "The referral is ready to schedule again." } },
    });
    const user = await signedInApp(m.fetch, HASH);
    await screen.findByRole("heading", { name: "Reconciliation" });
    await user.type(screen.getByLabelText("Unresolved appointment id"), "appt-1");
    await user.click(screen.getByRole("button", { name: "Find this appointment" }));
    expect(await screen.findByText(/version 4, state unresolved/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Resolution"), "cancel");
    await user.type(screen.getByLabelText(/Resolution reference/), "phone-2026-10-27");
    await user.type(screen.getByLabelText(/Why this resolution/), "the source has no booking");
    await user.click(screen.getByRole("button", { name: "Record this resolution" }));
    expect(await screen.findByText(/ready to schedule again/)).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/appointments/appt-1/resolve");
    expect(sent?.body).toEqual({
      resolution: "cancel",
      resolution_ref: "phone-2026-10-27",
      rationale: "the source has no booking",
      expected_version: 4,
    });
  });

  it("shows a refusal as an error, not an empty report", async () => {
    const m = mockFetch({ [REPORT]: err(403, "authorization_denied", "role not permitted") });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted to do this.");
    expect(screen.queryByText("There are no unresolved appointments.")).not.toBeInTheDocument();
    expect(screen.queryByText(/Dead letter/)).not.toBeInTheDocument();
  });

  it("disables refresh while offline", async () => {
    const m = mockFetch({ [REPORT]: report() });
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Refresh" });
    setOnline(false);
    expect(await screen.findByText(/cannot be refreshed/)).toBeInTheDocument();
    expect(screen.getByText(/cannot be recorded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Find this appointment" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Record this resolution" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Record this outcome" })).toBeDisabled();
    expect(screen.getByText(/An outcome waits/)).toBeInTheDocument();
  });

  it("records an outcome with the version just read", async () => {
    const m = mockFetch({
      [REPORT]: report(),
      "GET /api/v1/appointments/appt-1/outcome": { body: { appointment_id: "appt-1", state: "open", version: 0 } },
      "POST /api/v1/appointments/appt-1/outcome": { body: { appointment_id: "appt-1", state: "not_completed_patient", version: 1 } },
    });
    const user = await signedInApp(m.fetch, HASH);
    await screen.findByRole("heading", { name: "Reconciliation" });
    await user.type(screen.getByLabelText("Appointment id for the outcome"), "appt-1");
    await user.click(screen.getByRole("button", { name: "Load this outcome" }));
    expect(await screen.findByText(/State open. Version 0/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Outcome"), "reconcile_patient_noncompletion");
    await user.type(screen.getByLabelText(/Source reference/), "src-visit-1");
    await user.type(screen.getByLabelText(/^Cause/), "patient_declined");
    await user.type(screen.getByLabelText(/Why this outcome/), "the source confirmed the cancellation");
    await user.click(screen.getByRole("button", { name: "Record this outcome" }));
    expect(await screen.findByText("Outcome recorded. State not_completed_patient.")).toBeInTheDocument();
    const sent = m.calls.find((c) => c.method === "POST" && c.url === "/api/v1/appointments/appt-1/outcome");
    expect(sent?.body).toMatchObject({
      command: "reconcile_patient_noncompletion",
      expected_version: 0,
      source_ref: "src-visit-1",
      cause: "patient_declined",
      rationale: "the source confirmed the cancellation",
    });
  });
});
