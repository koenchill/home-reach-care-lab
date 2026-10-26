import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const GET = "GET /api/v1/evaluation";
const HASH = "#/evaluation";

const BODY = {
  synthetic: true,
  plain_language: "Ranking is roughly better than chance on synthetic data.",
  limitations: ["Fictional data from a disclosed generator.", "Clinical utility is unproven."],
  schema: "homereach.evaluation-report/1",
  subgroups: { east: { n: 10 } },
};

describe("evaluation report", () => {
  it("shows the summary and limitations and does not show subgroup numbers", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("heading", { name: "Evaluation report" })).toBeInTheDocument();
    expect(screen.getByText("The report says it is on synthetic data.")).toBeInTheDocument();
    expect(screen.getByText("Ranking is roughly better than chance on synthetic data.")).toBeInTheDocument();
    expect(screen.getByText("Clinical utility is unproven.")).toBeInTheDocument();
    expect(screen.getByText(/does not approve a model/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/east/);
    expect(screen.getByRole("link", { name: "Evaluation" })).toHaveAttribute("href", "#/evaluation");
    expect(m.calls.every((c) => c.method === "GET")).toBe(true);
    await expectNoA11yViolations();
  });

  it("shows a missing report as the service's refusal", async () => {
    const m = mockFetch({ [GET]: err(404, "not_found", "evaluation report has not been generated") });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("alert")).toHaveTextContent("not_found");
    expect(screen.queryByText(/synthetic data/)).not.toBeInTheDocument();
  });

  it("disables reload while offline", async () => {
    const m = mockFetch({ [GET]: { body: BODY } });
    await signedInApp(m.fetch, HASH);
    await screen.findByText("Clinical utility is unproven.");
    setOnline(false);
    expect(await screen.findByText(/The evaluation report cannot be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load again" })).toBeDisabled();
  });
});
