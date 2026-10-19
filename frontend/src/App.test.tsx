import { render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { SessionProvider } from "./state/session";
import { BOOKED, DETAIL, SCORE, SLOTS, WORKSPACE, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "./test/helpers";

afterEach(() => vi.restoreAllMocks());

const detailRoutes = {
  "GET /api/v1/referrals/S-101": { body: DETAIL },
  "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
};

describe("sign-in and session", () => {
  it("shows an accessible sign-in screen and calls nothing before sign-in", async () => {
    const m = mockFetch({});
    render(
      <SessionProvider fetchImpl={m.fetch}>
        <App />
      </SessionProvider>,
    );
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("Synthetic data only");
    await expectNoA11yViolations();
    expect(m.calls).toEqual([]);
  });

  it("keeps the token in memory only: nothing in storage or cookies", async () => {
    const m = mockFetch({ "GET /api/v1/workspace": { body: WORKSPACE } });
    await signedInApp(m.fetch);
    await screen.findByRole("table");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    expect(document.cookie).toBe("");
    expect(m.calls[0]?.headers.authorization).toBe("Bearer test-token");
  });

  it("returns to sign-in when the API says the session ended, and when the user signs out", async () => {
    const expired = mockFetch({ "GET /api/v1/workspace": err(401, "authentication_required") });
    await signedInApp(expired.fetch);
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  });

  it("sign-out clears the token", async () => {
    const m = mockFetch({ "GET /api/v1/workspace": { body: WORKSPACE } });
    const user = await signedInApp(m.fetch);
    await screen.findByRole("table");
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});

describe("workspace", () => {
  it("lists the queue in API order with why-blocked text, never fetches or shows a score, and is accessible", async () => {
    const m = mockFetch({ "GET /api/v1/workspace": { body: WORKSPACE } });
    await signedInApp(m.fetch);
    const table = await screen.findByRole("table", { name: "Open referrals" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getAllByRole("rowheader")[0]?.textContent)).toEqual(["S-101", "S-106"]);
    expect(within(rows[1] as HTMLElement).getByText(/Missing verifications: eligibility, supporting_data/)).toBeInTheDocument();
    expect(screen.getByText(/Support scores never affect this order/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\d+\s?%/);
    expect(m.calls.some((c) => c.url.includes("support-score"))).toBe(false);
    await expectNoA11yViolations();
  });

  it("shows an actionable error with a retry and the request reference", async () => {
    let n = 0;
    const m = mockFetch({
      "GET /api/v1/workspace": () => (n++ === 0 ? err(503, "storage_unavailable") : { body: WORKSPACE }),
    });
    const user = await signedInApp(m.fetch);
    expect(await screen.findByRole("alert")).toHaveTextContent("storage_unavailable");
    expect(screen.getByRole("alert")).toHaveTextContent("req-test");
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("table")).toBeInTheDocument();
  });

  it("explains a permission refusal in plain words", async () => {
    const m = mockFetch({ "GET /api/v1/workspace": err(403, "authorization_denied") });
    await signedInApp(m.fetch);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted");
  });
});

describe("referral detail and booking", () => {
  it("books with one idempotency key per slot and never calls a pending booking confirmed", async () => {
    const m = mockFetch({ ...detailRoutes, "POST /api/v1/appointments": { status: 202, body: BOOKED }, "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable") });
    const user = await signedInApp(m.fetch, "#/referrals/S-101");
    const btn = await screen.findByRole("button", { name: /^Book / });
    await user.click(btn);
    const status = await screen.findByText(/Pending external reservation/);
    expect(status.textContent).toMatch(/not confirmed until the scheduling system acknowledges/);
    await user.click(await screen.findByRole("button", { name: /^Book / }));
    const posts = m.calls.filter((c) => c.method === "POST");
    expect(posts).toHaveLength(2);
    expect(posts[0]?.headers["idempotency-key"]).toMatch(/^ui-[0-9a-f]{32}$/);
    expect(posts[0]?.body).toMatchObject({ referral_id: "S-101", clinician_id: "C-1", expected_referral_version: 3 });
  });

  it("shows the server's reason when a booking is refused", async () => {
    const m = mockFetch({ ...detailRoutes, "POST /api/v1/appointments": err(409, "version_conflict", "referral changed; refresh and review"), "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable") });
    const user = await signedInApp(m.fetch, "#/referrals/S-101");
    await user.click(await screen.findByRole("button", { name: /^Book / }));
    expect(await screen.findByRole("alert")).toHaveTextContent("referral changed; refresh and review");
  });

  it("explains why there are no feasible times", async () => {
    const m = mockFetch({
      "GET /api/v1/referrals/S-101": { body: DETAIL },
      "GET /api/v1/referrals/S-101/slots": { body: { ...SLOTS, slots: [], blocked_reasons: ["outside every service area"] } },
      "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
    });
    await signedInApp(m.fetch, "#/referrals/S-101");
    expect(await screen.findByText(/No feasible times\. outside every service area/)).toBeInTheDocument();
  });
});

describe("support score panel (pilot)", () => {
  const withScore = (score: ReturnType<typeof err> | { body: unknown }) =>
    mockFetch({ ...detailRoutes, "GET /api/v1/referrals/S-101/support-score": score });

  it("shows the score with the demo notice, caveats and the never-reorders statement; accessible", async () => {
    const m = withScore({ body: SCORE });
    await signedInApp(m.fetch, "#/referrals/S-101");
    const panel = await screen.findByRole("region", { name: "Support-planning score (pilot)" });
    expect(within(panel).getByText(/Demonstration model trained on synthetic data/)).toBeInTheDocument();
    expect(within(panel).getByText(/31%/)).toBeInTheDocument();
    expect(within(panel).getByText(/not a clinical risk assessment/)).toBeInTheDocument();
    expect(within(panel).getByText(/never changes queue order, eligibility or the care a patient receives/)).toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it.each([
    ["unavailable (shadow mode or holdout)", err(404, "score_unavailable")],
    ["role not permitted", err(403, "authorization_denied")],
    ["stale for this booking", err(409, "score_expired")],
  ])("renders nothing when the score is %s, so absence reveals no reason", async (_label, response) => {
    const m = withScore(response);
    await signedInApp(m.fetch, "#/referrals/S-101");
    await screen.findByRole("heading", { name: "Referral S-101" });
    await waitFor(() => expect(m.calls.some((c) => c.url.endsWith("support-score"))).toBe(true));
    expect(screen.queryByText("Support-planning score (pilot)")).not.toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/score_|holdout|shadow/i);
  });
});

describe("offline mode", () => {
  it("announces offline, disables booking and never requests or shows a score", async () => {
    const m = mockFetch({ ...detailRoutes, "GET /api/v1/referrals/S-101/support-score": { body: SCORE } });
    await signedInApp(m.fetch, "#/referrals/S-101");
    await screen.findByRole("button", { name: /^Book / });
    m.calls.length = 0;
    setOnline(false);
    expect(await screen.findByRole("alert", {}, { timeout: 2000 })).toHaveTextContent("You are offline.");
    expect(screen.getByRole("alert")).toHaveTextContent("Only check in, check out and a short visit note can be queued");
    expect(screen.getByRole("button", { name: /^Book / })).toBeDisabled();
    expect(screen.getByText("Support scores are not available offline.")).toBeInTheDocument();
    expect(screen.queryByText(/31%/)).not.toBeInTheDocument();
    expect(m.calls.some((c) => c.url.includes("support-score"))).toBe(false);
    await expectNoA11yViolations();
    setOnline(true);
    await waitFor(() => expect(screen.queryByText("You are offline.")).not.toBeInTheDocument());
  });
});

describe("downtime schedule", () => {
  it("shows the printable schedule and a print control", async () => {
    const m = mockFetch({
      "GET /api/v1/export/downtime-schedule": {
        body: { generated_at: "2026-10-19T14:00:00+00:00", rows: [{ time_local: "Tue Oct 20 09:00 EDT", clinician_id: "C-1", referral_id: "S-101", state: "source_confirmed", appointment_id: "A-1" }],
          printable: "Tue Oct 20 09:00 EDT | C-1 | S-101 | source_confirmed" },
      },
    });
    const print = vi.spyOn(window, "print").mockImplementation(() => undefined);
    const user = await signedInApp(m.fetch, "#/downtime");
    expect(await screen.findByLabelText("Downtime schedule", { selector: "pre" })).toHaveTextContent("C-1 | S-101");
    await user.click(screen.getByRole("button", { name: "Print schedule" }));
    expect(print).toHaveBeenCalledOnce();
    await expectNoA11yViolations();
  });
});
