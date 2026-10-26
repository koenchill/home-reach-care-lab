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
    expect(screen.getByText("2 pending.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open identity reviews" })).toHaveAttribute("href", "#/identity-reviews");
    expect(screen.getByRole("link", { name: "Reconciliation" })).toHaveAttribute("href", "#/reconciliation");
    expect(screen.queryByRole("button", { name: /resolve/i })).not.toBeInTheDocument();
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
        identity_reviews_pending: 0,
      }),
    });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByText("There are no unresolved appointments.")).toBeInTheDocument();
    expect(screen.getByText("Dead letter: 0.")).toBeInTheDocument();
    expect(screen.getByText("0 pending.")).toBeInTheDocument();
    expect(screen.queryByRole("listitem")).not.toBeInTheDocument();
    expect(screen.getAllByText("None").length).toBeGreaterThan(0);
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
    expect(screen.getByRole("button", { name: "Refresh" })).toBeDisabled();
  });
});
