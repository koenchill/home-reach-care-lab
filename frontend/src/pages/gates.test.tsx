import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const GET = "GET /api/v1/system/human-gates";
const HASH = "#/human-gates";

const BODY = {
  open_count: 18,
  signed_count: 0,
  gates: [
    {
      id: "H0.1",
      title: "Decision charter, intended use, decision owners",
      phase: "0",
      accountable_role: "Process/product lead + clinical lead",
      status: "open",
      code_ready: "The charter template lists each task.",
      held: "Owners are unassigned.",
    },
    {
      id: "H7.1",
      title: "Penetration test, incident exercise, final acceptance",
      phase: "7",
      accountable_role: "Security + clinical + engineering + product",
      status: "open",
      code_ready: "Runbooks exist.",
      held: "Final acceptance is not given.",
    },
  ],
};

describe("human gates", () => {
  it("lists the open gates and does not sign one", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("heading", { name: "Decisions still open" })).toBeInTheDocument();
    expect(screen.getByText(/does not sign a gate/)).toBeInTheDocument();
    expect(screen.getByText("18 open. 0 signed.")).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "H0.1" })).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "H7.1" })).toBeInTheDocument();
    expect(screen.getAllByText("Open")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Open decisions" })).toHaveAttribute("href", HASH);
    expect(m.calls.every((c) => c.method === "GET")).toBe(true);
    await expectNoA11yViolations();
  });

  it("shows a refusal", async () => {
    const m = mockFetch({ [GET]: err(403, "authorization_denied") });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted");
    expect(screen.queryByRole("rowheader", { name: "H0.1" })).not.toBeInTheDocument();
  });

  it("says the list cannot be loaded while offline", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("rowheader", { name: "H0.1" });
    setOnline(false);
    expect(await screen.findByText(/Open decisions cannot be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load again" })).toBeDisabled();
  });
});
