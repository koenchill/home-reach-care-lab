import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Handler } from "../test/helpers";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
});

const LEASE = "POST /api/v1/offline/leases";
const SCHEDULE = "GET /api/v1/offline/schedule";
const SYNC = "POST /api/v1/offline-sync";

const iso = (ms: number) => new Date(ms).toISOString();

const lease: Handler = () => ({
  body: { lease_token: "lease-1", expires_at: iso(Date.now() + 8 * 3600_000), allowed_actions: ["check_in", "check_out", "visit_note"], denied_actions: ["referral.read"] },
});

const schedule = {
  body: {
    generated_at: iso(Date.now()),
    fields: ["appointment_id", "referral_id", "start", "end", "state", "assignment_version"],
    visits: [
      { appointment_id: "A-1", referral_id: "S-101", start: iso(Date.now() + 3600_000), end: iso(Date.now() + 7200_000), state: "source_confirmed", assignment_version: 1 },
      { appointment_id: "A-2", referral_id: "S-102", start: iso(Date.now() + 9000_000), end: iso(Date.now() + 12600_000), state: "checked_in", assignment_version: 1 },
    ],
  },
};

const accepted = (init: RequestInit) => {
  const events = (JSON.parse(String(init.body)) as { events: { client_event_id: string }[] }).events;
  return {
    body: {
      results: events.map((e) => ({ client_event_id: e.client_event_id, status: "accepted", code: null, detail: "accepted", occurred_at: iso(Date.now()), requires_reauth: false, applied: true })),
    },
  };
};

async function loaded(routes: Record<string, unknown> = {}) {
  const m = mockFetch({ [LEASE]: lease, [SCHEDULE]: schedule, ...routes } as never);
  const user = await signedInApp(m.fetch, "#/visits");
  await user.click(await screen.findByRole("button", { name: "Load today's visits" }));
  await screen.findByRole("table", { name: "Visits for this shift" });
  return { m, user };
}

describe("my visits", () => {
  it("loads the visits for the shift, offers only what each visit allows, and is accessible", async () => {
    const { m } = await loaded();
    expect(m.calls.find((c) => c.url.endsWith("/offline/leases"))?.body).toMatchObject({ device_id: expect.stringMatching(/^web-/) });
    expect(screen.getByRole("button", { name: "Check in A-1" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Check out A-1" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Check out A-2" })).toBeEnabled();
    expect(screen.getByText(/Authorized for offline work until/)).toBeInTheDocument();
    expect(screen.getByText(/Nothing is saved on this device/)).toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("shows a refusal to load, and no table", async () => {
    const m = mockFetch({ [LEASE]: err(403, "forbidden", "You may not work offline.") });
    const user = await signedInApp(m.fetch, "#/visits");
    await user.click(await screen.findByRole("button", { name: "Load today's visits" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Your visits could not be loaded: You may not work offline.");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("records while offline, shows it as queued everywhere, and sends it once the connection is back", async () => {
    const synced = vi.fn(accepted);
    const { m, user } = await loaded({ [SYNC]: synced });
    setOnline(false);
    await user.click(await screen.findByRole("button", { name: "Check in A-1" }));
    expect(screen.getByText("(queued)")).toBeInTheDocument();
    expect(screen.getAllByText(/waiting to send/).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Load today's visits" })).toBeDisabled();
    expect(synced).not.toHaveBeenCalled();
    setOnline(true);
    await waitFor(() => expect(synced).toHaveBeenCalledTimes(1));
    const sent = m.calls.find((c) => c.url.endsWith("/offline-sync"))?.body as { lease_token: string; events: { action: string; appointment_id: string }[] };
    expect(sent.lease_token).toBe("lease-1");
    expect(sent.events).toMatchObject([{ action: "check_in", appointment_id: "A-1" }]);
    await waitFor(() => expect(screen.queryByText("(queued)")).not.toBeInTheDocument());
    expect(screen.queryByText(/waiting to send/)).not.toBeInTheDocument();
    const row = screen.getByRole("row", { name: /S-101/ });
    expect(within(row).getByText(/checked in/)).toBeInTheDocument();
  });

  it("queues a note and shows its words in the waiting list", async () => {
    const { user } = await loaded();
    setOnline(false);
    await user.click(screen.getByRole("button", { name: "Add note to A-2" }));
    await user.type(screen.getByLabelText(/Note for A-2/), "Running late");
    await user.click(screen.getByRole("button", { name: "Queue note" }));
    expect(screen.getByRole("heading", { name: "Waiting to send" })).toBeInTheDocument();
    expect(screen.getByText(/Note for A-2 at .*: Running late/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/Note for A-2/)).not.toBeInTheDocument();
  });

  it("keeps what the server did not accept for the person to resolve, and lets them dismiss it", async () => {
    const conflict: Handler = (init) => {
      const ids = (JSON.parse(String(init.body)) as { events: { client_event_id: string }[] }).events.map((e) => e.client_event_id);
      return {
        body: { results: ids.map((id) => ({ client_event_id: id, status: "conflict", code: "assignment_changed", detail: "The visit was reassigned.", occurred_at: iso(Date.now()), requires_reauth: false, applied: false })) },
      };
    };
    const { user } = await loaded({ [SYNC]: conflict });
    await user.click(screen.getByRole("button", { name: "Check in A-1" }));
    expect(await screen.findByRole("heading", { name: "Not accepted by the server" })).toBeInTheDocument();
    expect(screen.getByText(/The visit was reassigned/)).toBeInTheDocument();
    expect(screen.getByText(/1 events were not accepted by the server/)).toBeInTheDocument();
    const row = screen.getByRole("row", { name: /S-101/ });
    expect(within(row).getByText(/source confirmed/)).toBeInTheDocument(); // the server's record stands
    await user.click(screen.getByRole("button", { name: /Dismiss Check-in for A-1/ }));
    expect(screen.queryByRole("heading", { name: "Not accepted by the server" })).not.toBeInTheDocument();
  });

  it("does not retry a request the server refused outright", async () => {
    const refused = vi.fn(() => err(403, "lease_invalid", "The lease is not valid."));
    const { user } = await loaded({ [SYNC]: refused });
    await user.click(screen.getByRole("button", { name: "Check in A-1" }));
    expect(await screen.findByText(/The lease is not valid/)).toBeInTheDocument();
    expect(refused).toHaveBeenCalledTimes(1);
  });

  it("sets aside only the event at fault when a whole batch is refused, keeps its words on screen, and sends the rest", async () => {
    const sizes: number[] = [];
    const picky: Handler = (init) => {
      const events = (JSON.parse(String(init.body)) as { events: { action: string }[] }).events;
      sizes.push(events.length);
      return events.some((e) => e.action === "visit_note") ? err(422, "validation_error", "The request was not valid.") : accepted(init);
    };
    const { user } = await loaded({ [SYNC]: picky });
    setOnline(false);
    await user.click(screen.getByRole("button", { name: "Check in A-1" }));
    await user.click(screen.getByRole("button", { name: "Add note to A-2" }));
    await user.type(screen.getByLabelText(/Note for A-2/), "Gate code changed");
    await user.click(screen.getByRole("button", { name: "Queue note" }));
    await user.click(screen.getByRole("button", { name: "Check out A-2" }));
    setOnline(true);
    expect(await screen.findByText(/Your note was: Gate code changed/)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText(/waiting to send/)).not.toBeInTheDocument());
    expect(sizes).toEqual([3, 1, 1, 1]);
    expect(screen.getAllByRole("button", { name: /^Dismiss/ })).toHaveLength(1);
    expect(within(screen.getByRole("row", { name: /S-101/ })).getByText(/checked in/)).toBeInTheDocument();
    expect(within(screen.getByRole("row", { name: /S-102/ })).getByText(/documentation pending/)).toBeInTheDocument();
  });

  it("keeps the person signed in, with their note, when the server does not accept the lease", async () => {
    const { user } = await loaded({ [SYNC]: () => err(401, "lease_expired", "The lease is not valid.") });
    await user.click(screen.getByRole("button", { name: "Add note to A-2" }));
    await user.type(screen.getByLabelText(/Note for A-2/), "Dog in the yard");
    await user.click(screen.getByRole("button", { name: "Queue note" }));
    expect(await screen.findByText(/Your note was: Dog in the yard/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  });

  it("keeps the events waiting after a clash, because sending them again is harmless", async () => {
    const clash = vi.fn(() => err(409, "version_conflict", "concurrent change"));
    const { user } = await loaded({ [SYNC]: clash });
    await user.click(screen.getByRole("button", { name: "Check in A-1" }));
    await waitFor(() => expect(clash).toHaveBeenCalledTimes(1));
    expect(screen.getAllByText(/waiting to send/).length).toBeGreaterThan(0);
    expect(screen.queryByRole("heading", { name: "Not accepted by the server" })).not.toBeInTheDocument();
  });

  it("asks the browser to confirm before the page is closed while events are unsent, and not otherwise", async () => {
    const { user } = await loaded();
    const closing = () => {
      const e = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(e);
      return e.defaultPrevented;
    };
    expect(closing()).toBe(false);
    setOnline(false);
    await user.click(screen.getByRole("button", { name: "Check in A-1" }));
    expect(closing()).toBe(true);
  });

  it("forgets everything when the person signs out", async () => {
    const { user } = await loaded();
    setOnline(false);
    await user.click(screen.getByRole("button", { name: "Check in A-1" }));
    expect(screen.getAllByText(/waiting to send/).length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    setOnline(true);
    await user.type(screen.getByLabelText("Access token"), "test-token");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("button", { name: "Load today's visits" })).toBeEnabled();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByText(/waiting to send/)).not.toBeInTheDocument();
  });
});
