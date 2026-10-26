import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/access-matrix";
const GET = "GET /api/v1/access/matrix";

const BODY = {
  version: "1",
  default: "deny",
  rules: [
    {
      action: "referral.read",
      roles: ["coordinator", "scheduler"],
      purposes: ["treatment_coordination"],
      data_class: "phi",
      require_assignment: false,
      max_sensitivity: "restricted",
      machine_only: false,
      emergency_ok: true,
      notes: "",
    },
  ],
};

describe("access matrix", () => {
  it("shows the rules and does not offer a way to change them", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("heading", { name: "Access matrix" })).toBeInTheDocument();
    expect(screen.getByText(/does not change anyone's access/)).toBeInTheDocument();
    expect(screen.getByText("The default is to refuse.")).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "referral.read" })).toBeInTheDocument();
    expect(screen.getByText("coordinator, scheduler")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /save|edit|grant/i })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Access matrix" })).toHaveAttribute("href", "#/access-matrix");
    expect(m.calls.every((c) => c.method === "GET")).toBe(true);
    await expectNoA11yViolations();
  });

  it("shows a refusal and no rule", async () => {
    const m = mockFetch({ [GET]: err(403, "authorization_denied") });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted");
    expect(screen.queryByRole("rowheader", { name: "referral.read" })).not.toBeInTheDocument();
  });

  it("disables a reload while offline", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("rowheader", { name: "referral.read" });
    setOnline(false);
    expect(await screen.findByText(/The access matrix cannot be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeDisabled();
  });
});
