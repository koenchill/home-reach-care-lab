import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const GET = "GET /api/v1/system/recovery-epoch";
const HASH = "#/recovery-epoch";

describe("recovery epoch", () => {
  it("shows a behind epoch and does not offer to advance it", async () => {
    const m = mockFetch({ [GET]: { body: { epoch: 4, stored: 3, configured_floor: 4, behind: true } } });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("heading", { name: "Recovery epoch" })).toBeInTheDocument();
    expect(screen.getByText("This server is behind the recovery epoch.")).toBeInTheDocument();
    expect(screen.getAllByText("4")).toHaveLength(2);
    expect(screen.getByText("3")).toBeInTheDocument();
    expect(screen.getByText(/does not advance it/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /advance/i })).not.toBeInTheDocument();
    expect(m.calls.every((c) => c.method === "GET")).toBe(true);
    expect(screen.getByRole("link", { name: "Recovery epoch" })).toHaveAttribute("href", "#/recovery-epoch");
    await expectNoA11yViolations();
  });

  it("shows when the server is not behind", async () => {
    const m = mockFetch({ [GET]: { body: { epoch: 2, stored: 2, configured_floor: 1, behind: false } } });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByText("This server is not behind the recovery epoch.")).toBeInTheDocument();
  });

  it("shows a refusal", async () => {
    const m = mockFetch({ [GET]: err(403, "authorization_denied") });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted");
    expect(screen.queryByText(/behind the recovery epoch/)).not.toBeInTheDocument();
  });

  it("disables reload while offline", async () => {
    const m = mockFetch({ [GET]: { body: { epoch: 2, stored: 2, configured_floor: 1, behind: false } } });
    await signedInApp(m.fetch, HASH);
    await screen.findByText("This server is not behind the recovery epoch.");
    setOnline(false);
    expect(await screen.findByText(/The recovery epoch cannot be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load again" })).toBeDisabled();
  });
});
