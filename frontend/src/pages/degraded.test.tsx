import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const GET = "GET /api/v1/system/degraded-modes";
const HASH = "#/degraded";

const BODY = {
  current: { scoring: "shadow" },
  modes: [
    {
      dependency: "scheduler",
      condition: "writeback to the authoritative scheduler failing",
      continues: ["proposals", "pending reservations held locally"],
      stops: ["source confirmation of new bookings"],
      staff_message: "Bookings are pending until the scheduling system acknowledges them.",
      owner_role: "reconciliation_owner",
      recovery_check: "outbox drains",
      never: ["show a pending booking as confirmed"],
    },
  ],
};

describe("degraded modes", () => {
  it("shows this server's scoring state and the catalog, and does not call the rows an outage", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("heading", { name: "Degraded modes" })).toBeInTheDocument();
    expect(screen.getByText(/not a report that those dependencies have failed/)).toBeInTheDocument();
    expect(screen.getByText(/computed in shadow/)).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "scheduler" })).toBeInTheDocument();
    expect(screen.getByText("show a pending booking as confirmed")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Degraded modes" })).toHaveAttribute("href", "#/degraded");
    expect(m.calls.every((c) => c.method === "GET")).toBe(true);
    await expectNoA11yViolations();
  });

  it("shows a refusal", async () => {
    const m = mockFetch({ [GET]: err(403, "authorization_denied") });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted");
    expect(screen.queryByRole("rowheader", { name: "scheduler" })).not.toBeInTheDocument();
  });

  it("says the catalog cannot be loaded while offline", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("rowheader", { name: "scheduler" });
    setOnline(false);
    expect(await screen.findByText(/Degraded modes cannot be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load again" })).toBeDisabled();
  });
});
