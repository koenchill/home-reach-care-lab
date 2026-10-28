import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const GET = "GET /api/v1/system/open-work";
const HASH = "#/open-work";

const BODY = {
  open_count: 10,
  signed_count: 0,
  rows: [
    {
      id: "OPS-8",
      repo_does: "A staging plan names the decided shape.",
      stays_open: "The plan is not applied.",
      status: "open",
    },
    {
      id: "GOV-10",
      repo_does: "The working targets are readable.",
      stays_open: "Those targets are not accepted.",
      status: "open",
    },
  ],
};

describe("open work", () => {
  it("lists the ten open rows and does not close one", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("heading", { name: "Ten rows, still open" })).toBeInTheDocument();
    expect(screen.getByText(/does not apply a plan/)).toBeInTheDocument();
    expect(screen.getByText("10 open. 0 signed.")).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "OPS-8" })).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "GOV-10" })).toBeInTheDocument();
    expect(screen.getByText("The plan is not applied.")).toBeInTheDocument();
    expect(screen.getAllByText("Open")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Open work" })).toHaveAttribute("href", HASH);
    expect(m.calls.every((c) => c.method === "GET")).toBe(true);
    await expectNoA11yViolations();
  });

  it("shows a refusal", async () => {
    const m = mockFetch({ [GET]: err(403, "authorization_denied") });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted");
    expect(screen.queryByRole("rowheader", { name: "OPS-8" })).not.toBeInTheDocument();
  });

  it("says the list cannot be loaded while offline", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("rowheader", { name: "OPS-8" });
    setOnline(false);
    expect(await screen.findByText(/Open work cannot be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load again" })).toBeDisabled();
  });
});
