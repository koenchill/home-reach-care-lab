import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DETAIL, SLOTS, err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  setOnline(true);
});

const HASH = "#/referrals/S-101";
const POST = "POST /api/v1/referrals/S-101/verifications";

function routes(referral = DETAIL) {
  return {
    "GET /api/v1/referrals/S-101": { body: referral },
    "GET /api/v1/referrals/S-101/slots": { body: SLOTS },
    "GET /api/v1/referrals/S-101/support-score": err(404, "score_unavailable"),
  };
}

async function fill(user: Awaited<ReturnType<typeof signedInApp>>, rationale = "order is on file") {
  await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "order");
  fireEvent.change(screen.getByLabelText("Effective from"), { target: { value: "2026-10-26T10:30" } });
  await user.type(screen.getByLabelText(/Source reference/), "ord-14");
  if (rationale) await user.type(screen.getByLabelText(/Why this verification/), rationale);
}

describe("record a verification", () => {
  it("lists what the service returned and records one of the five kinds, and is accessible", async () => {
    const recorded = {
      ...DETAIL,
      verifications: [{ kind: "eligibility", effective_from: "2026-10-01T15:00:00+00:00", expires_at: null, rationale: "hidden", source_ref: "secret" }],
    };
    const m = mockFetch({ ...routes(recorded), [POST]: { status: 201, body: { ...DETAIL, state: "ready" } } });
    const user = await signedInApp(m.fetch, HASH);
    const table = await screen.findByRole("table", { name: "Recorded verifications" });
    expect(within(table).getByRole("rowheader", { name: "Eligibility" })).toBeInTheDocument();
    expect(within(table).getByText("No expiry")).toBeInTheDocument();
    expect(within(table).queryByText("hidden")).not.toBeInTheDocument();
    expect(within(table).queryByText("secret")).not.toBeInTheDocument();
    const options = within(screen.getByRole("combobox", { name: "Kind" })).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["Choose a kind", "Order", "Eligibility", "Agreement to service", "Supporting data", "Authorization"]);
    expect(screen.getByRole("button", { name: "Record verification" })).toBeDisabled();
    await fill(user);
    await user.click(screen.getByRole("button", { name: "Record verification" }));
    expect(await screen.findByText("Verification recorded: Order.")).toBeInTheDocument();
    const sent = m.calls.find((c) => c.method === "POST" && c.url === "/api/v1/referrals/S-101/verifications");
    expect(sent?.body).toMatchObject({
      kind: "order",
      effective_from: new Date("2026-10-26T10:30").toISOString(),
      source_ref: "ord-14",
      rationale: "order is on file",
    });
    expect(sent?.body).not.toHaveProperty("expires_at");
    await expectNoA11yViolations();
  });

  it("does not record a blank rationale", async () => {
    const m = mockFetch(routes());
    const user = await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Record verification" });
    await fill(user, "   ");
    expect(screen.getByRole("button", { name: "Record verification" })).toBeDisabled();
    expect(m.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("shows a refusal and leaves the form", async () => {
    const m = mockFetch({ ...routes(), [POST]: err(403, "authorization_denied", "role not permitted") });
    const user = await signedInApp(m.fetch, HASH);
    await screen.findByText("No verifications are recorded.");
    await fill(user);
    await user.click(screen.getByRole("button", { name: "Record verification" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("role not permitted");
    expect(screen.queryByText(/Verification recorded/)).not.toBeInTheDocument();
    expect(screen.getByLabelText(/Source reference/)).toHaveValue("ord-14");
  });

  it("disables recording while offline", async () => {
    const m = mockFetch(routes());
    await signedInApp(m.fetch, HASH);
    await screen.findByRole("button", { name: "Record verification" });
    setOnline(false);
    expect(await screen.findByText(/A verification cannot be recorded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record verification" })).toBeDisabled();
  });
});
