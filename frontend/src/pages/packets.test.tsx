import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const GET = "GET /api/v1/system/decision-packets";
const HASH = "#/decisions";

const BODY = {
  open_count: 8,
  signed_count: 0,
  packets: [
    {
      order: 1,
      gates: "H0.3, H2.1",
      who: "Platform + privacy/security",
      action: "Sign the agreement and open the account.",
      written: "Azure East US and Entra ID are the selected names.",
      held: "This list does not create an account.",
      status: "open",
    },
    {
      order: 8,
      gates: "H0.8",
      who: "Platform operations",
      action: "Accept the written targets.",
      written: "Those three numbers are the working targets.",
      held: "This list does not record a capacity result.",
      status: "open",
    },
  ],
};

describe("decision packets", () => {
  it("lists the eight open decisions and does not perform one", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("heading", { name: "Eight decisions to start" })).toBeInTheDocument();
    expect(screen.getByText(/does not sign a gate/)).toBeInTheDocument();
    expect(screen.getByText("This list does not create an account.")).toBeInTheDocument();
    expect(screen.getByText("8 open. 0 signed.")).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "1" })).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "8" })).toBeInTheDocument();
    expect(screen.getByText("H0.3, H2.1")).toBeInTheDocument();
    expect(screen.getAllByText("Open")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Start here" })).toHaveAttribute("href", HASH);
    expect(m.calls.every((c) => c.method === "GET")).toBe(true);
    await expectNoA11yViolations();
  });

  it("shows a refusal", async () => {
    const m = mockFetch({ [GET]: err(403, "authorization_denied") });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted");
    expect(screen.queryByRole("rowheader", { name: "1" })).not.toBeInTheDocument();
  });

  it("says the list cannot be loaded while offline", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("rowheader", { name: "1" });
    setOnline(false);
    expect(await screen.findByText(/These decisions cannot be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load again" })).toBeDisabled();
  });
});
