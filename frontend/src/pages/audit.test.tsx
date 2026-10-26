import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/audit";
const LIST = "GET /api/v1/audit";

function row(seq: number) {
  return {
    seq,
    ts: "2026-10-19T14:00:00+00:00",
    kind: "read",
    actor: "aud-1",
    action: "referral.read",
    object: "referral:S-101",
    purpose: "audit",
    result: "allow",
    details: { note: "secret-detail" },
    hash: "abc",
  };
}

describe("audit chain", () => {
  it("shows the chain without details, and the next page", async () => {
    const m = mockFetch({
      [LIST]: { body: { items: [row(1)], next_cursor: "1" } },
      "GET /api/v1/audit?cursor=1": { body: { items: [row(2)], next_cursor: null } },
    });
    const user = await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("heading", { name: "Audit chain" })).toBeInTheDocument();
    expect(screen.getByText(/details are not shown/)).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "1" })).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/secret-detail/);
    expect(document.body.textContent).not.toMatch(/\babc\b/);
    expect(screen.getByText("There is a further page. This list is not complete.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show the next page" }));
    expect(await screen.findByRole("rowheader", { name: "2" })).toBeInTheDocument();
    expect(screen.getByText("This list is complete. There is no further page.")).toBeInTheDocument();
    expect(m.calls.every((c) => c.method === "GET")).toBe(true);
    expect(screen.getByRole("link", { name: "Audit chain" })).toHaveAttribute("href", "#/audit");
    await expectNoA11yViolations();
  });

  it("shows a refusal and no record", async () => {
    const m = mockFetch({ [LIST]: err(403, "authorization_denied") });
    await signedInApp(m.fetch, HASH);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted");
    expect(screen.queryByRole("rowheader", { name: "1" })).not.toBeInTheDocument();
  });

  it("disables the next page while offline", async () => {
    const m = mockFetch({ [LIST]: { body: { items: [row(1)], next_cursor: "1" } } });
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("rowheader", { name: "1" });
    setOnline(false);
    expect(await screen.findByText(/The audit chain cannot be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show the next page" })).toBeDisabled();
  });
});
