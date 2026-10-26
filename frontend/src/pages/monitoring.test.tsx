import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const GET = "GET /api/v1/monitoring/model";
const HASH = "#/monitoring";

function report(drift: Record<string, unknown>) {
  return {
    model_version: "booking-logreg-757ccf81",
    approval_status: "unapproved",
    demo_only: true,
    model_expires_at: "2026-11-01T00:00:00Z",
    display_mode: "shadow",
    windows: { baseline_days: 30, recent_days: 7 },
    drift,
    thresholds: { psi_watch: 0.1, psi_action: 0.25, min_window: 200 },
  };
}

describe("model monitoring", () => {
  it("shows insufficient data as not a clean bill of health and does not pause display", async () => {
    const m = mockFetch({
      [GET]: {
        body: report({
          status: "insufficient_data",
          baseline_n: 3,
          recent_n: 1,
          features: {},
          score: null,
          overall: "unknown",
          note: "drift cannot be assessed; this is not a clean bill of health",
        }),
      },
    });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("heading", { name: "Model monitoring" })).toBeInTheDocument();
    expect(screen.getByText("Not enough data. This is not a clean bill of health.")).toBeInTheDocument();
    expect(screen.getByText("drift cannot be assessed; this is not a clean bill of health")).toBeInTheDocument();
    expect(screen.getByText("unapproved")).toBeInTheDocument();
    expect(screen.getByText("The report says this model is a demonstration.")).toBeInTheDocument();
    expect(screen.getByText(/does not pause it|does not pause score display|This page does not pause/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /pause/i })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Model monitoring" })).toHaveAttribute("href", "#/monitoring");
    expect(m.calls.every((c) => c.method === "GET")).toBe(true);
    await expectNoA11yViolations();
  });

  it("shows an assessed feature row and the report's recommendation", async () => {
    const m = mockFetch({
      [GET]: {
        body: report({
          status: "assessed",
          baseline_n: 200,
          recent_n: 200,
          features: { lead_days: { psi: 0.02, level: "stable" } },
          score: { psi: 0.04, level: "stable" },
          overall: "stable",
          recommendation: "none",
        }),
      },
    });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("rowheader", { name: "lead_days" })).toBeInTheDocument();
    expect(screen.getByText("none")).toBeInTheDocument();
    expect(screen.getByText("Overall: stable.")).toBeInTheDocument();
  });

  it("shows a refusal", async () => {
    const m = mockFetch({ [GET]: err(403, "authorization_denied") });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted");
    expect(screen.queryByText("unapproved")).not.toBeInTheDocument();
  });

  it("disables reload while offline", async () => {
    const m = mockFetch({
      [GET]: {
        body: report({
          status: "insufficient_data",
          baseline_n: 0,
          recent_n: 0,
          features: {},
          score: null,
          overall: "unknown",
        }),
      },
    });
    await signedInApp(m.fetch, HASH);
    await screen.findByText("Not enough data. This is not a clean bill of health.");
    setOnline(false);
    expect(await screen.findByText(/Model monitoring cannot be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load again" })).toBeDisabled();
  });
});
