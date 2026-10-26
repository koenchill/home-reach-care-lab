import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { IdentityReviewItem, IdentityReviewPage } from "../api/types";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const LIST = "GET /api/v1/identity-reviews";
const DECIDE = "POST /api/v1/identity-reviews/idr-1/decision";

function review(over: Partial<IdentityReviewItem> = {}): IdentityReviewItem {
  return {
    id: "idr-1",
    referral_id: "S-101",
    reason: "possible_duplicate",
    status: "pending",
    created_at: "2026-10-24T12:00:00+00:00",
    guidance: "Never merge on a guess: link only with evidence the records are the same person.",
    ...over,
  };
}

function page(items: IdentityReviewItem[], next_cursor: string | null = null): { body: IdentityReviewPage } {
  return { body: { items, next_cursor } };
}

describe("identity reviews", () => {
  it("lists pending reviews oldest-first as the API returns them, and is accessible", async () => {
    const m = mockFetch({
      [LIST]: page([
        review(),
        review({ id: "idr-2", referral_id: "S-202", reason: "identifier_conflict", created_at: "2026-10-25T12:00:00+00:00" }),
      ]),
    });
    await signedInApp(m.fetch, "#/identity-reviews");
    const table = await screen.findByRole("table", { name: "Pending identity reviews" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0] as HTMLElement).getByRole("link", { name: "S-101" })).toHaveAttribute("href", "#/referrals/S-101");
    expect(within(rows[0] as HTMLElement).getByText("Possible duplicate of another record")).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByText("The source issued this identifier to an existing patient")).toBeInTheDocument();
    expect(screen.getByText("Never merge on a guess: link only with evidence the records are the same person.")).toBeInTheDocument();
    expect(screen.getByText(/not a legal deadline/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Identity reviews" })).toHaveAttribute("href", "#/identity-reviews");
    expect(screen.queryByText(/identifier_token|demographic/)).not.toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("says plainly when nothing is pending", async () => {
    const m = mockFetch({ [LIST]: page([]) });
    await signedInApp(m.fetch, "#/identity-reviews");
    expect(await screen.findByText("There are no pending identity reviews.")).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Pending identity reviews" })).not.toBeInTheDocument();
  });

  it("records a link only after a decision and a rationale, then drops that review from the list", async () => {
    let decided = false;
    const m = mockFetch({
      [LIST]: () => page(decided ? [] : [review()]),
      [DECIDE]: () => {
        decided = true;
        return { body: { id: "idr-1", status: "linked" } };
      },
    });
    const user = await signedInApp(m.fetch, "#/identity-reviews");
    await user.click(await screen.findByRole("button", { name: "Decide idr-1" }));
    const submit = screen.getByRole("button", { name: "Record decision" });
    expect(submit).toBeDisabled();
    await user.click(screen.getByRole("radio", { name: "Same person: link the records" }));
    expect(submit).toBeDisabled();
    await user.type(screen.getByRole("textbox"), "   ");
    expect(submit).toBeDisabled();
    await user.clear(screen.getByRole("textbox"));
    await user.type(screen.getByRole("textbox"), "source comparison matches");
    await user.click(submit);
    expect(await screen.findByText("Review idr-1 recorded: same person.")).toBeInTheDocument();
    expect(await screen.findByText("There are no pending identity reviews.")).toBeInTheDocument();
    const sent = m.calls.find((c) => c.method === "POST");
    expect(sent?.body).toEqual({ decision: "link", rationale: "source comparison matches" });
  });

  it("shows the service refusal and leaves the review pending", async () => {
    const m = mockFetch({
      [LIST]: page([review({ reason: "identifier_conflict" })]),
      [DECIDE]: err(422, "validation_error", "the source issued this identifier to the existing patient; correct it at the source or link"),
    });
    const user = await signedInApp(m.fetch, "#/identity-reviews");
    await user.click(await screen.findByRole("button", { name: "Decide idr-1" }));
    await user.click(screen.getByRole("radio", { name: "Different people: keep them distinct" }));
    await user.type(screen.getByRole("textbox"), "they look different");
    await user.click(screen.getByRole("button", { name: "Record decision" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("correct it at the source or link");
    expect(screen.getByRole("link", { name: "S-101" })).toBeInTheDocument();
  });

  it("follows the next page and does not repeat a review", async () => {
    const m = mockFetch({
      [LIST]: page([review()], "c-2"),
      "GET /api/v1/identity-reviews?cursor=c-2": page([review(), review({ id: "idr-2", referral_id: "S-202" })]),
    });
    const user = await signedInApp(m.fetch, "#/identity-reviews");
    await user.click(await screen.findByRole("button", { name: "Show more reviews" }));
    await waitFor(() => expect(screen.getAllByRole("row")).toHaveLength(3));
    expect(screen.getAllByRole("link", { name: "S-101" })).toHaveLength(1);
    expect(screen.getByRole("link", { name: "S-202" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show more reviews" })).not.toBeInTheDocument();
  });

  it("disables a decision while offline", async () => {
    const m = mockFetch({ [LIST]: page([review()]) });
    await signedInApp(m.fetch, "#/identity-reviews");
    await screen.findByRole("table", { name: "Pending identity reviews" });
    setOnline(false);
    expect(await screen.findByText(/A decision cannot be recorded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Decide idr-1" })).toBeDisabled();
  });

  it("shows a refusal to load as an error, not an empty queue", async () => {
    const m = mockFetch({ [LIST]: err(403, "authorization_denied", "role not permitted") });
    await signedInApp(m.fetch, "#/identity-reviews");
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted to do this.");
    expect(screen.queryByText("There are no pending identity reviews.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});
