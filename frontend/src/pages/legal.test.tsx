import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { LegalHold, LegalHoldPage } from "../api/types";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const LIST = "GET /api/v1/legal-holds";
const PLACE = "POST /api/v1/legal-holds";
const RELEASE = "POST /api/v1/legal-holds/lh-1/release";

function hold(over: Partial<LegalHold> = {}): LegalHold {
  return {
    id: "lh-1", scope_kind: "patient", scope_ref: "pt-101", matter_ref: "CASE-14", placed_by: "priv-1",
    placed_at: "2026-10-20T12:00:00+00:00", active: true, released_by: null, released_at: null, release_ref: null, ...over,
  };
}

function page(items: LegalHold[], next_cursor: string | null = null): { body: LegalHoldPage } {
  return { body: { items, next_cursor } };
}

describe("legal holds", () => {
  it("lists active holds and does not show a rationale, and is accessible", async () => {
    const m = mockFetch({ [LIST]: page([hold(), hold({ id: "lh-2", scope_kind: "tenant", scope_ref: "*", matter_ref: "CASE-2" })]) });
    await signedInApp(m.fetch, "#/legal-holds");
    const table = await screen.findByRole("table", { name: "Legal holds" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0] as HTMLElement).getByRole("rowheader")).toHaveTextContent("Patient pt-101");
    expect(within(rows[0] as HTMLElement).getByText("CASE-14")).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByRole("rowheader")).toHaveTextContent("Whole tenant");
    expect(screen.queryByText(/rationale/i)).toBeInTheDocument(); // the form says the rationale is not shown again
    expect(screen.queryByText(/why the hold/i)).toBeInTheDocument();
    expect(m.calls.some((c) => JSON.stringify(c.body ?? "").includes("ssn"))).toBe(false);
    await expectNoA11yViolations();
  });

  it("says plainly when nothing is active", async () => {
    const m = mockFetch({ [LIST]: page([]) });
    await signedInApp(m.fetch, "#/legal-holds");
    expect(await screen.findByText("There are no active legal holds.")).toBeInTheDocument();
  });

  it("places a tenant hold only with a well-formed matter reference and a rationale", async () => {
    let placed = false;
    const m = mockFetch({
      [LIST]: () => page(placed ? [hold({ id: "lh-9", scope_kind: "tenant", scope_ref: "*", matter_ref: "CASE-9" })] : []),
      [PLACE]: () => {
        placed = true;
        return { body: hold({ id: "lh-9", scope_kind: "tenant", scope_ref: "*", matter_ref: "CASE-9" }) };
      },
    });
    const user = await signedInApp(m.fetch, "#/legal-holds");
    await screen.findByText("There are no active legal holds.");
    const submit = screen.getByRole("button", { name: "Place hold" });
    expect(submit).toBeDisabled();
    await user.type(screen.getByRole("textbox", { name: /Matter reference/ }), "no");
    await user.type(screen.getByRole("textbox", { name: /Why the hold is needed/ }), "litigation hold");
    expect(submit).toBeDisabled();
    expect(m.calls.filter((c) => c.method === "POST")).toHaveLength(0);
    await user.clear(screen.getByRole("textbox", { name: /Matter reference/ }));
    await user.type(screen.getByRole("textbox", { name: /Matter reference/ }), "CASE-9");
    await user.click(submit);
    expect(await screen.findByText("Hold lh-9 placed.")).toBeInTheDocument();
    expect(within(await screen.findByRole("table", { name: "Legal holds" })).getByRole("rowheader")).toHaveTextContent("Whole tenant");
    const sent = m.calls.find((c) => c.method === "POST");
    expect(sent?.body).toEqual({ scope_kind: "tenant", scope_ref: null, matter_ref: "CASE-9", rationale: "litigation hold" });
  });

  it("releases a hold and drops it from the active list", async () => {
    let released = false;
    const m = mockFetch({
      [LIST]: () => page(released ? [] : [hold()]),
      [RELEASE]: () => {
        released = true;
        return { body: hold({ active: false, released_by: "priv-1", released_at: "2026-10-26T12:00:00+00:00", release_ref: "REL-1" }) };
      },
    });
    const user = await signedInApp(m.fetch, "#/legal-holds");
    await user.click(await screen.findByRole("button", { name: "Release lh-1" }));
    await user.type(screen.getByRole("textbox", { name: /Release reference/ }), "REL-1");
    await user.type(screen.getByRole("textbox", { name: /Why it can be released/ }), "matter closed");
    await user.click(screen.getByRole("button", { name: "Release hold" }));
    expect(await screen.findByText("Hold lh-1 released.")).toBeInTheDocument();
    expect(await screen.findByText("There are no active legal holds.")).toBeInTheDocument();
  });

  it("follows the next page without repeating a hold", async () => {
    const m = mockFetch({
      [LIST]: page([hold()], "c-2"),
      "GET /api/v1/legal-holds?cursor=c-2": page([hold(), hold({ id: "lh-2", matter_ref: "CASE-2", scope_ref: "pt-202" })]),
    });
    const user = await signedInApp(m.fetch, "#/legal-holds");
    await user.click(await screen.findByRole("button", { name: "Show more holds" }));
    await waitFor(() => expect(screen.getAllByRole("row")).toHaveLength(3));
    expect(screen.getAllByText("CASE-14")).toHaveLength(1);
    expect(screen.getByText("CASE-2")).toBeInTheDocument();
  });

  it("disables placing and releasing while offline", async () => {
    const m = mockFetch({ [LIST]: page([hold()]) });
    await signedInApp(m.fetch, "#/legal-holds");
    await screen.findByRole("table", { name: "Legal holds" });
    setOnline(false);
    expect(await screen.findByText(/cannot be placed or released/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Release lh-1" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Place hold" })).toBeDisabled();
  });

  it("shows a refusal to load as an error, not an empty list", async () => {
    const m = mockFetch({ [LIST]: err(403, "authorization_denied", "role not permitted") });
    await signedInApp(m.fetch, "#/legal-holds");
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted to do this.");
    expect(screen.queryByText("There are no active legal holds.")).not.toBeInTheDocument();
  });
});
