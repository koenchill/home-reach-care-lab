import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { DisclosureItem, DisclosurePage } from "../api/types";
import { formatDateTime } from "../components/format";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/disclosures";

function item(over: Partial<DisclosureItem> = {}): DisclosureItem {
  return { disclosed_to: "source-ehr", purpose: "treatment", at: "2026-10-01T15:00:00+00:00", by: "worker-1", ...over };
}

function page(patient_ref: string, items: DisclosureItem[], next_cursor: string | null = null): { body: DisclosurePage } {
  return { body: { patient_ref, items, next_cursor, recorded: ["Each booking sent to the scheduler."], not_recorded: ["Staff opening a record."] } };
}

async function lookUp(user: Awaited<ReturnType<typeof signedInApp>>, ref: string) {
  await user.clear(screen.getByRole("textbox", { name: "Patient reference the service already uses" }));
  await user.type(screen.getByRole("textbox", { name: "Patient reference the service already uses" }), ref);
  await user.click(screen.getByRole("button", { name: "Look up" }));
}

describe("disclosures", () => {
  it("does not look anyone up until a reference is entered, then shows that log, and is accessible", async () => {
    const m = mockFetch({ "GET /api/v1/patients/pt-x/disclosures": page("pt-x", [item(), item({ at: "2026-10-02T15:00:00+00:00", by: "worker-2", purpose: "payment", disclosed_to: "payer-x" })]) });
    const user = await signedInApp(m.fetch, HASH);
    expect(screen.getByRole("button", { name: "Look up" })).toBeDisabled();
    expect(m.calls.some((c) => c.url.includes("/disclosures"))).toBe(false);
    expect(screen.getByText(/no list of patients/)).toBeInTheDocument();
    expect(screen.getByText(/does not send a notice/)).toBeInTheDocument();
    await lookUp(user, "pt-x");
    const table = await screen.findByRole("table", { name: "Disclosures" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0] as HTMLElement).getByRole("rowheader")).toHaveTextContent(formatDateTime("2026-10-01T15:00:00+00:00"));
    expect(within(rows[0] as HTMLElement).getByText("source-ehr")).toBeInTheDocument();
    expect(within(rows[0] as HTMLElement).getByText("treatment")).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByText("worker-2")).toBeInTheDocument();
    expect(screen.getByText("Reference pt-x.")).toBeInTheDocument();
    expect(screen.getByText("This is the whole log for this reference.")).toBeInTheDocument();
    expect(screen.queryByRole("columnheader", { name: /note/i })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Disclosures" })).toHaveAttribute("href", "#/disclosures");
    expect(m.calls.filter((c) => c.url.includes("/disclosures")).map((c) => c.url)).toEqual(["/api/v1/patients/pt-x/disclosures"]);
    await expectNoA11yViolations();
  });

  it("encodes the reference and replaces the previous log", async () => {
    const m = mockFetch({
      "GET /api/v1/patients/a%2Fb/disclosures": page("a/b", [item({ by: "worker-a" })]),
      "GET /api/v1/patients/pt-y/disclosures": page("pt-y", [item({ by: "worker-y", disclosed_to: "other" })]),
    });
    const user = await signedInApp(m.fetch, HASH);
    await lookUp(user, "a/b");
    expect(await screen.findByText("worker-a")).toBeInTheDocument();
    await lookUp(user, "pt-y");
    expect(await screen.findByText("worker-y")).toBeInTheDocument();
    expect(screen.queryByText("worker-a")).not.toBeInTheDocument();
    expect(screen.getByText("Reference pt-y.")).toBeInTheDocument();
  });

  it("does not present an empty log as proof that nothing was disclosed, and says what the log covers", async () => {
    const m = mockFetch({ "GET /api/v1/patients/pt-none/disclosures": page("pt-none", []) });
    const user = await signedInApp(m.fetch, HASH);
    await lookUp(user, "pt-none");
    expect(await screen.findByText(/does not show that nothing was disclosed/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "What this log records" })).toBeInTheDocument();
    expect(screen.getByText("Each booking sent to the scheduler.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "What this log leaves out" })).toBeInTheDocument();
    expect(screen.getByText("Staff opening a record.")).toBeInTheDocument();
    await expectNoA11yViolations();
    expect(screen.getByText("This is the whole log for this reference.")).toBeInTheDocument();
  });

  it("follows the next page and says the log is whole only on the last one", async () => {
    const m = mockFetch({
      "GET /api/v1/patients/pt-x/disclosures": page("pt-x", [item()], "c-2"),
      "GET /api/v1/patients/pt-x/disclosures?cursor=c-2": page("pt-x", [item({ at: "2026-10-03T15:00:00+00:00", by: "worker-2" })]),
    });
    const user = await signedInApp(m.fetch, HASH);
    await lookUp(user, "pt-x");
    expect(await screen.findByText("This is not the whole log. There is a further page.")).toBeInTheDocument();
    expect(screen.queryByText("This is the whole log for this reference.")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show more disclosures" }));
    await waitFor(() => expect(screen.getByText("worker-2")).toBeInTheDocument());
    expect(screen.getByText("worker-1")).toBeInTheDocument();
    expect(screen.getByText("This is the whole log for this reference.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show more disclosures" })).not.toBeInTheDocument();
  });

  it("shows a refusal as an error, not an empty log", async () => {
    const m = mockFetch({ "GET /api/v1/patients/pt-x/disclosures": err(403, "authorization_denied", "role not permitted") });
    const user = await signedInApp(m.fetch, HASH);
    await lookUp(user, "pt-x");
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is not permitted to do this.");
    expect(screen.queryByText(/The log has no entry/)).not.toBeInTheDocument();
    expect(screen.queryByText("This is the whole log for this reference.")).not.toBeInTheDocument();
  });

  it("disables lookup and the next page while offline", async () => {
    const m = mockFetch({ "GET /api/v1/patients/pt-x/disclosures": page("pt-x", [item()], "c-2") });
    const user = await signedInApp(m.fetch, HASH);
    await lookUp(user, "pt-x");
    await screen.findByRole("button", { name: "Show more disclosures" });
    setOnline(false);
    expect(await screen.findByText(/cannot be made/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Look up" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Show more disclosures" })).toBeDisabled();
  });
});
