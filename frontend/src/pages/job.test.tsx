import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BOOKED, DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const JOB = "GET /api/v1/jobs/ob-1";

const LOADED = {
  id: "ob-1",
  topic: "schedule.writeback",
  status: "done",
  attempts: 1,
  created_at: "2026-10-26T15:00:00Z",
};

function routes() {
  return {
    "GET /api/v1/referrals/S-101": { body: DETAIL },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
  };
}

describe("booking job", () => {
  it("reads the job a booking created and does not treat a finished job as confirmation", async () => {
    const m = mockFetch({
      ...routes(),
      "POST /api/v1/appointments": { status: 202, body: { ...BOOKED, job: { id: "ob-1", status: "pending" } } },
      [JOB]: { body: LOADED },
    });
    const user = await signedInApp(m.fetch, HASH);
    await user.click(await screen.findByRole("button", { name: /^Book / }));
    expect(await screen.findByText("The job finished. That does not confirm the visit.")).toBeInTheDocument();
    expect(screen.getByText(/not confirmed until the scheduling system acknowledges/)).toBeInTheDocument();
    expect(m.calls.some((c) => c.url === "/api/v1/jobs/ob-1")).toBe(true);
    await expectNoA11yViolations();
  });

  it("looks up a job id and shows a refusal", async () => {
    const m = mockFetch({ ...routes(), [JOB]: err(404, "not_found", "job not found") });
    const user = await signedInApp(m.fetch, HASH);
    expect(screen.getByRole("button", { name: "Check booking job" })).toBeDisabled();
    await user.type(await screen.findByLabelText(/Job id/), "ob-1");
    await user.click(screen.getByRole("button", { name: "Check booking job" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("not_found");
    expect(screen.queryByText(/does not confirm the visit/)).not.toBeInTheDocument();
  });

  it("does not check a blank job id", async () => {
    const m = mockFetch(routes());
    const user = await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Check booking job" });
    await user.type(screen.getByLabelText(/Job id/), "   ");
    expect(screen.getByRole("button", { name: "Check booking job" })).toBeDisabled();
    expect(m.calls.some((c) => c.url.includes("/jobs/"))).toBe(false);
  });

  it("disables the check while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Check booking job" });
    setOnline(false);
    expect(await screen.findByText(/A booking job cannot be checked/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Check booking job" })).toBeDisabled();
  });
});
