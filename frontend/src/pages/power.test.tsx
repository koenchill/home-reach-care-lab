import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/power";
const POST = "POST /api/v1/experiments/power-calculation";

const RESULT = {
  required_per_arm: 384,
  assumptions: {
    baseline_rate: 0.2,
    min_detectable_effect: 0.05,
    alpha: 0.05,
    power: 0.8,
    test: "two-sided two-proportion z, normal approximation",
    equal_allocation: true,
  },
};

describe("sample size", () => {
  it("calculates a sample size and does not create or start an experiment", async () => {
    const m = mockFetch({ [POST]: { body: RESULT } });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/does not create an experiment/)).toBeInTheDocument();
    expect(screen.getByText(/not an ethics determination/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /start/i })).not.toBeInTheDocument();
    await user.type(screen.getByLabelText(/Baseline rate/), "0.2");
    await user.type(screen.getByLabelText(/Smallest absolute change/), "0.05");
    await user.click(screen.getByRole("button", { name: "Calculate sample size" }));
    expect(await screen.findByText("Required per arm: 384.")).toBeInTheDocument();
    expect(screen.getByText("two-sided two-proportion z, normal approximation")).toBeInTheDocument();
    expect(screen.getByText("The calculation assumes equal allocation.")).toBeInTheDocument();
    const sent = m.calls.find((c) => c.url === "/api/v1/experiments/power-calculation");
    expect(sent?.body).toEqual({ baseline_rate: 0.2, min_detectable_effect: 0.05, alpha: 0.05, power: 0.8 });
    expect(m.calls.filter((c) => c.method === "POST").map((c) => c.url)).toEqual(["/api/v1/experiments/power-calculation"]);
    expect(screen.getByRole("link", { name: "Sample size" })).toHaveAttribute("href", "#/power");
    await expectNoA11yViolations();
  });

  it("does not send a blank rate", async () => {
    const m = mockFetch({ [POST]: { body: RESULT } });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("button", { name: "Calculate sample size" })).toBeDisabled();
    expect(m.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("shows the service's refusal", async () => {
    const m = mockFetch({ [POST]: err(422, "validation_error", "baseline_rate must be between 0 and 1") });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText(/Baseline rate/), "2");
    await user.type(screen.getByLabelText(/Smallest absolute change/), "0.05");
    await user.click(screen.getByRole("button", { name: "Calculate sample size" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("baseline_rate must be between 0 and 1");
    expect(screen.queryByText(/Required per arm/)).not.toBeInTheDocument();
  });

  it("disables the calculation while offline", async () => {
    const m = mockFetch({ [POST]: { body: RESULT } });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText(/Baseline rate/), "0.2");
    await user.type(screen.getByLabelText(/Smallest absolute change/), "0.05");
    setOnline(false);
    expect(await screen.findByText(/A sample size cannot be calculated/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Calculate sample size" })).toBeDisabled();
  });
});
