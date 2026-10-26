import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals";
const LIST = "GET /api/v1/referrals";

const ROW = {
  id: "S-101",
  service: "skilled_visit",
  state: "ready",
  service_priority: 1,
  waiting_days: 6,
  next_action: "Review feasible slots and propose a visit",
  hold_reason: null,
  support_score: 0.42,
};

describe("referral list", () => {
  it("lists every state without a score, and links to the referral", async () => {
    const m = mockFetch({
      [LIST]: { body: { items: [ROW], next_cursor: null } },
    });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("heading", { name: "Referrals" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "S-101" })).toHaveAttribute("href", "#/referrals/S-101");
    expect(screen.getByText("This list is complete. There is no further page.")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/0\.42/);
    expect(screen.getByRole("link", { name: "Referrals" })).toHaveAttribute("href", "#/referrals");
    expect(m.calls.every((c) => c.method === "GET")).toBe(true);
    await expectNoA11yViolations();
  });

  it("asks for one state, then the next page, and is complete only on the last page", async () => {
    const m = mockFetch({
      [LIST]: { body: { items: [ROW], next_cursor: null } },
      "GET /api/v1/referrals?state=ready": {
        body: { items: [{ ...ROW, support_score: undefined }], next_cursor: "c2" },
      },
      "GET /api/v1/referrals?state=ready&cursor=c2": {
        body: { items: [{ ...ROW, id: "S-110", state: "ready" }], next_cursor: null },
      },
    });
    const user = await signedInApp(m.fetch, HASH);
    await screen.findByRole("link", { name: "S-101" });
    await user.selectOptions(screen.getByLabelText("State"), "ready");
    await user.click(screen.getByRole("button", { name: "Show this state" }));
    expect(await screen.findByText("There is a further page. This list is not complete.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show the next page" }));
    expect(await screen.findByRole("link", { name: "S-110" })).toBeInTheDocument();
    expect(screen.getByText("This list is complete. There is no further page.")).toBeInTheDocument();
    expect(m.calls.some((c) => c.url === "/api/v1/referrals?state=ready")).toBe(true);
    expect(m.calls.some((c) => c.url === "/api/v1/referrals?state=ready&cursor=c2")).toBe(true);
  });

  it("shows the service's refusal and no referral", async () => {
    const m = mockFetch({ [LIST]: err(403, "authorization_denied") });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted");
    expect(screen.queryByRole("link", { name: "S-101" })).not.toBeInTheDocument();
  });

  it("disables the list while offline", async () => {
    const m = mockFetch({ [LIST]: { body: { items: [ROW], next_cursor: "c2" } } });
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("link", { name: "S-101" });
    setOnline(false);
    expect(await screen.findByText(/Referrals cannot be listed/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show this state" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Show the next page" })).toBeDisabled();
  });
});
