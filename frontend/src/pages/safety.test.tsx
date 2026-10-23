import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { SafetyAlert, SafetyAlerts } from "../api/types";
import { WORKSPACE, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
});

const LIST = "GET /api/v1/safety/alerts";
const ACK = "POST /api/v1/safety/alerts/sa-000000000001/acknowledge";
const CLOSE = "POST /api/v1/safety/alerts/sa-000000000001/close";

function alert(over: Partial<SafetyAlert> = {}): SafetyAlert {
  return {
    id: "sa-000000000001", state: "open", level: "backup", respond_now: "operations_leader", appointment_id: "A-77", clinician_id: "C-3",
    last_known_location_ref: "gps-ref-77", planned_end: "2026-10-21T15:00:00+00:00", raised_at: "2026-10-21T15:15:00+00:00", minutes_open: 12,
    primary: "on_call_supervisor", backup: "operations_leader", welfare_check_route: "welfare_check_protocol_v1",
    acknowledged_by: null, acknowledged_at: null, disposition: null, disposition_note: null, disposition_by: null, closed_at: null, ...over,
  };
}

function list(alerts: SafetyAlert[]): { body: SafetyAlerts } {
  return {
    body: {
      as_of: "2026-10-21T15:27:00+00:00", clocks_minutes: { grace: 15, primary_ack: 10, backup_ack: 10 }, alerts,
      limits: ["Nothing here calls, messages or pages anyone."],
    },
  };
}

describe("safety alerts", () => {
  it("shows each open alert with where to look, how long it has been open and who should be responding now, and is accessible", async () => {
    const m = mockFetch({ [LIST]: list([alert(), alert({ id: "sa-000000000002", state: "open", level: "primary", respond_now: "on_call_supervisor", minutes_open: 3 })]) });
    await signedInApp(m.fetch, "#/safety");
    const table = await screen.findByRole("table", { name: "Safety alerts" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    const first = rows[0] as HTMLElement;
    expect(within(first).getByRole("rowheader")).toHaveTextContent("sa-000000000001");
    expect(within(first).getByText(/Visit A-77, clinician C-3, planned end/)).toBeInTheDocument();
    expect(within(first).getByText("gps-ref-77")).toBeInTheDocument();
    expect(within(first).getByText("12 minutes")).toBeInTheDocument();
    expect(within(first).getByText("Not acknowledged: backup responder now")).toBeInTheDocument();
    expect(within(first).getByText("Responding now: operations leader")).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByText("Waiting for the first responder")).toBeInTheDocument();
    expect(screen.getByText(/Grace 15 minutes after planned end; 10 minutes for the first responder/)).toBeInTheDocument();
    expect(screen.getByText("Nothing here calls, messages or pages anyone.")).toBeInTheDocument();
    expect(screen.getByText(/does not call or message anyone/)).toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("says plainly when there is nothing open", async () => {
    const m = mockFetch({ [LIST]: list([]) });
    await signedInApp(m.fetch, "#/safety");
    expect(await screen.findByText("There are no open alerts.")).toBeInTheDocument();
  });

  it("acknowledges an alert and then shows who has it", async () => {
    let acknowledged = false;
    const m = mockFetch({
      [LIST]: () => list([acknowledged ? alert({ state: "acknowledged", level: "acknowledged", respond_now: null, acknowledged_by: "oncall-1" }) : alert()]),
      [ACK]: () => {
        acknowledged = true;
        return { body: alert({ state: "acknowledged", level: "acknowledged", respond_now: null, acknowledged_by: "oncall-1" }) };
      },
    });
    const user = await signedInApp(m.fetch, "#/safety");
    await user.click(await screen.findByRole("button", { name: "Acknowledge sa-000000000001" }));
    expect(await screen.findByText("Alert sa-000000000001 acknowledged.")).toBeInTheDocument();
    expect(await screen.findByText("Acknowledged by oncall-1")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Acknowledge sa-000000000001" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record outcome for sa-000000000001" })).toBeInTheDocument();
  });

  it("will not record an outcome until one is chosen, then sends it with the comment and shows the closed alert", async () => {
    let closed = false;
    const done = alert({ state: "closed", level: "closed", respond_now: null, disposition: "safe", disposition_by: "oncall-1", disposition_note: "Reached by phone", acknowledged_by: "oncall-1" });
    const m = mockFetch({
      [LIST]: () => list([closed ? done : alert()]),
      [CLOSE]: () => {
        closed = true;
        return { body: done };
      },
    });
    const user = await signedInApp(m.fetch, "#/safety");
    await user.click(await screen.findByRole("button", { name: "Record outcome for sa-000000000001" }));
    const submit = screen.getByRole("button", { name: "Record outcome" });
    expect(submit).toBeDisabled();
    expect(screen.getByText("The outcome cannot be changed once recorded.")).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: /clinician safe/ }));
    await user.type(screen.getByLabelText(/What was done and who was reached/), "Reached by phone");
    await user.click(submit);
    expect(await screen.findByText("Alert sa-000000000001 closed.")).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url.endsWith("/close"));
    expect(sent?.body).toEqual({ outcome: "safe", comment: "Reached by phone" });
    expect(await screen.findByText("Closed: clinician safe, by oncall-1")).toBeInTheDocument();
    expect(screen.getByText("Reached by phone")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Record outcome for/ })).not.toBeInTheDocument();
  });

  it("shows the server's refusal and leaves the alert as it was", async () => {
    const m = mockFetch({ [LIST]: list([alert()]), [ACK]: err(409, "version_conflict", "already acknowledged by oncall-2") });
    const user = await signedInApp(m.fetch, "#/safety");
    await user.click(await screen.findByRole("button", { name: "Acknowledge sa-000000000001" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That was not recorded: already acknowledged by oncall-2");
  });

  it("warns that the list may be out of date when a refresh fails, and keeps showing the last list", async () => {
    let calls = 0;
    const m = mockFetch({ [LIST]: () => (++calls === 1 ? list([alert()]) : err(503, "unavailable", "down")) });
    const user = await signedInApp(m.fetch, "#/safety");
    await screen.findByRole("table", { name: "Safety alerts" });
    expect(screen.getByText(/The list refreshes every 30 seconds/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Refresh now" }));
    expect(await screen.findByText(/could not be refreshed and may be out of date/)).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Safety alerts" })).toBeInTheDocument();
    expect(screen.queryByText(/The list refreshes every 30 seconds/)).not.toBeInTheDocument();
  });

  it("refreshes by itself every 30 seconds", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let calls = 0;
      const m = mockFetch({ [LIST]: () => (++calls, list([alert()])) });
      await signedInApp(m.fetch, "#/safety");
      await screen.findByRole("table", { name: "Safety alerts" });
      expect(calls).toBe(1);
      await vi.advanceTimersByTimeAsync(30_000);
      await waitFor(() => expect(calls).toBe(2));
    } finally {
      vi.useRealTimers();
    }
  });

  it("disables recording and says the list may be stale while offline", async () => {
    const m = mockFetch({ [LIST]: list([alert()]) });
    await signedInApp(m.fetch, "#/safety");
    await screen.findByRole("table", { name: "Safety alerts" });
    setOnline(false);
    expect(await screen.findByText(/You are offline. This list may be out of date/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Acknowledge sa-000000000001" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Record outcome for sa-000000000001" })).toBeDisabled();
    setOnline(true);
  });

  it("shows a refusal to load as an error with a retry, not an empty list", async () => {
    const m = mockFetch({ [LIST]: err(403, "authorization_denied", "role not permitted") });
    await signedInApp(m.fetch, "#/safety");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText("There are no open alerts.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

describe("safety alert strip on other pages", () => {
  const WORKSPACE_ROUTE = { "GET /api/v1/workspace": { body: WORKSPACE } };

  it("tells a responder on any page how many alerts are open and how many nobody has acknowledged, with a link", async () => {
    const m = mockFetch({
      ...WORKSPACE_ROUTE,
      [LIST]: list([alert(), alert({ id: "sa-000000000002", state: "acknowledged", level: "acknowledged", acknowledged_by: "oncall-1" }), alert({ id: "sa-000000000003", state: "closed", level: "closed" })]),
    });
    await signedInApp(m.fetch, "#/");
    const strip = await screen.findByText("Open safety alerts: 2. Not yet acknowledged: 1.");
    expect(strip.closest("[role=alert]")).not.toBeNull();
    expect(screen.getByRole("link", { name: "Open safety alerts" })).toHaveAttribute("href", "#/safety");
    await expectNoA11yViolations();
  });

  it("says nothing when the person may not see alerts, and does not ask again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let asked = 0;
      const m = mockFetch({ ...WORKSPACE_ROUTE, [LIST]: () => (++asked, err(403, "authorization_denied")) });
      await signedInApp(m.fetch, "#/");
      await screen.findByRole("table", { name: "Open referrals" });
      await waitFor(() => expect(asked).toBe(1));
      await vi.advanceTimersByTimeAsync(90_000);
      expect(asked).toBe(1);
      expect(screen.queryByRole("link", { name: "Open safety alerts" })).not.toBeInTheDocument();
      expect(screen.queryByText(/Open safety alerts:|safety alert list could not/)).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows nothing when the list is current and empty", async () => {
    const m = mockFetch({ ...WORKSPACE_ROUTE, [LIST]: list([]) });
    await signedInApp(m.fetch, "#/");
    await screen.findByRole("table", { name: "Open referrals" });
    await waitFor(() => expect(m.calls.some((c) => c.url.endsWith("/safety/alerts"))).toBe(true));
    expect(screen.queryByRole("link", { name: "Open safety alerts" })).not.toBeInTheDocument();
  });

  it("warns that it may be out of date when a responder's list cannot be refreshed, and keeps the last counts", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let n = 0;
      const m = mockFetch({ ...WORKSPACE_ROUTE, [LIST]: () => (++n === 1 ? list([alert()]) : err(503, "unavailable")) });
      await signedInApp(m.fetch, "#/");
      await screen.findByText("Open safety alerts: 1. Not yet acknowledged: 1.");
      await vi.advanceTimersByTimeAsync(30_000);
      expect(await screen.findByText(/safety alert list could not be refreshed and may be out of date/)).toBeInTheDocument();
      expect(screen.getByText("Open safety alerts: 1. Not yet acknowledged: 1.")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("is not shown on the alerts page, which shows the list itself, and does not poll twice there", async () => {
    let n = 0;
    const m = mockFetch({ [LIST]: () => (++n, list([alert()])) });
    await signedInApp(m.fetch, "#/safety");
    await screen.findByRole("table", { name: "Safety alerts" });
    expect(screen.queryByRole("link", { name: "Open safety alerts" })).not.toBeInTheDocument();
    expect(n).toBe(1);
  });
});
