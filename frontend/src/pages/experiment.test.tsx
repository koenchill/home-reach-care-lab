import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/experiment";
const GET = "GET /api/v1/experiments/exp-1";
const REPORT = "GET /api/v1/experiments/exp-1/report";

const EXPERIMENT = {
  id: "exp-1",
  title: "Usual care comparison",
  status: "draft",
  arms: [{ key: "usual", label: "Usual", interventions: ["reminder"], score_visible: false }],
  holdout_fraction: 0.1,
  primary_metric: "attended",
  required_per_arm: 384,
  approval_ref: "case-1",
  started_at: null,
  stopped_at: null,
};

const REPORT_BODY = {
  experiment: EXPERIMENT,
  assigned_by_arm: { usual: 10 },
  interventions_by_arm: { usual: { reminder: 4 } },
  sample_ratio_check: { status: "insufficient_data", n: 10 },
  progress: { smallest_arm: 10, required_per_arm: 384, complete: false },
  note: "Outcomes are analysed offline under the pre-registered plan after the label horizon matures; this report contains assignment and delivery counts only.",
};

describe("experiment lookup", () => {
  it("reads one experiment and its counts, and does not start, stop, or assign", async () => {
    const m = mockFetch({
      [GET]: { body: EXPERIMENT },
      [REPORT]: { body: REPORT_BODY },
    });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByText(/does not start the experiment/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Assign" })).not.toBeInTheDocument();
    await user.type(screen.getByLabelText(/Experiment id/), "exp-1");
    await user.click(screen.getByRole("button", { name: "Look up" }));
    expect(await screen.findByRole("heading", { name: "Usual care comparison" })).toBeInTheDocument();
    expect(screen.getByText("draft")).toBeInTheDocument();
    expect(screen.getByText(/does not decide whether that reference is an ethics determination/)).toBeInTheDocument();
    expect(screen.getByText(/The score is not shown on this arm/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\breminder\b/);
    await user.click(screen.getByRole("button", { name: "Show assignment counts" }));
    expect(await screen.findByText(/Outcomes are analysed offline/)).toBeInTheDocument();
    expect(screen.getByText("Too few assignments to check the ratio. That is not a clean bill of health.")).toBeInTheDocument();
    expect(screen.getByText(/has not reached the calculated size/)).toBeInTheDocument();
    expect(screen.getAllByRole("rowheader", { name: "usual" })).toHaveLength(2);
    expect(screen.getByText("reminder")).toBeInTheDocument();
    expect(m.calls.filter((c) => c.method !== "GET")).toEqual([]);
    expect(screen.getByRole("link", { name: "Experiment" })).toHaveAttribute("href", "#/experiment");
    await expectNoA11yViolations();
  });

  it("does not look up a blank id", async () => {
    const m = mockFetch({ [GET]: { body: EXPERIMENT } });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("button", { name: "Look up" })).toBeDisabled();
    expect(m.calls.some((c) => c.url.startsWith("/api/v1/experiments"))).toBe(false);
  });

  it("shows a refusal and not the experiment", async () => {
    const m = mockFetch({ [GET]: err(404, "not_found", "experiment not found") });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText(/Experiment id/), "exp-1");
    await user.click(screen.getByRole("button", { name: "Look up" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("not_found");
    expect(screen.queryByRole("heading", { name: "Usual care comparison" })).not.toBeInTheDocument();
  });

  it("disables the lookup while offline", async () => {
    const m = mockFetch({ [GET]: { body: EXPERIMENT } });
    const user = await signedInApp(m.fetch, HASH);
    await user.type(screen.getByLabelText(/Experiment id/), "exp-1");
    setOnline(false);
    expect(await screen.findByText(/An experiment cannot be read/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Look up" })).toBeDisabled();
  });
});
