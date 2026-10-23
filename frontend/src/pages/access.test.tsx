import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AccessReport } from "../api/types";
import { err, expectNoA11yViolations, mockFetch, setOnline, signedInApp } from "../test/helpers";

afterEach(() => vi.restoreAllMocks());

const DIGEST = "ab".repeat(32);
const REPORT_URL = "GET /api/v1/access/review-report";

function report(over: Partial<AccessReport> = {}): AccessReport {
  return {
    window_days: 90,
    as_of: "2026-10-21T14:00:00+00:00",
    digest: DIGEST,
    totals: { subjects: 3, privileged: 1, dormant: 1, suspended: 1, break_glass_grants: 2, break_glass_uses: 1, reviews_pending: 1, reviews_overdue: 0, reviews_inappropriate: 0 },
    principals: [
      { subject: "admin-1", roles: ["tenant_admin"], privileged: true, first_seen_at: "2026-09-01T12:00:00+00:00", last_seen_at: "2026-10-21T13:00:00+00:00", dormant: false, suspended: false, suspended_at: null, suspended_by: null, restore_requested_by: null, restore_requested_at: null },
      { subject: "coord-1", roles: ["coordinator"], privileged: false, first_seen_at: "2026-01-01T12:00:00+00:00", last_seen_at: "2026-02-01T12:00:00+00:00", dormant: true, suspended: false, suspended_at: null, suspended_by: null, restore_requested_by: null, restore_requested_at: null },
      { subject: "temp-1", roles: ["scheduler"], privileged: false, first_seen_at: "2026-09-02T12:00:00+00:00", last_seen_at: "2026-10-01T12:00:00+00:00", dormant: false, suspended: true, suspended_at: "2026-10-02T12:00:00+00:00", suspended_by: "admin-1", restore_requested_by: null, restore_requested_at: null },
    ],
    break_glass: [
      {
        id: "bg-000000000001", subject: "coord-1", roles: ["coordinator"], reason: "Patient unreachable and the on-call lead is away", state: "ended",
        granted_at: "2026-10-20T12:00:00+00:00", expires_at: "2026-10-20T13:00:00+00:00", ended_at: "2026-10-20T12:30:00+00:00", ended_by: "coord-1",
        use_count: 1, last_used_at: "2026-10-20T12:10:00+00:00",
        review: { status: "pending", due_at: "2026-10-23T12:30:00+00:00", outcome: null, by: null, at: null, comment: null },
        uses: [{ audit_seq: 41, at: "2026-10-20T12:10:00+00:00", action: "referral.read", object: "S-101" }], uses_truncated: false,
      },
      {
        id: "bg-000000000002", subject: "coord-1", roles: ["coordinator"], reason: "Second emergency during the same shift", state: "active",
        granted_at: "2026-10-21T13:00:00+00:00", expires_at: "2026-10-21T14:30:00+00:00", ended_at: null, ended_by: null, use_count: 0, last_used_at: null,
        review: { status: "open", due_at: null, outcome: null, by: null, at: null, comment: null }, uses: [], uses_truncated: false,
      },
    ],
    attestation: { last_attested_at: "2026-07-01T12:00:00+00:00", last_attested_by: "priv-1", due_again_at: "2026-10-01T12:00:00+00:00", overdue: true, every_days: 90 },
    limits: ["Roles are granted and removed in the identity provider."],
    ...over,
  };
}

const SUSPENDED = { subject: "coord-1", suspended: true, suspended_at: "2026-10-21T14:00:00+00:00", note: "Also remove or disable this subject in the identity provider." };

describe("access review", () => {
  it("shows the report: totals, people with their status, grants with their uses and review state, and is accessible", async () => {
    const m = mockFetch({ [REPORT_URL]: { body: report() } });
    await signedInApp(m.fetch, "#/access");
    expect(await screen.findByRole("heading", { name: "Access review" })).toBeInTheDocument();
    expect(await screen.findByText(/3 people seen, 1 privileged, 1 dormant, 1 suspended/)).toBeInTheDocument();
    const people = screen.getByRole("table", { name: "People seen" });
    const rows = within(people).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getByRole("rowheader").textContent)).toEqual(["admin-1", "coord-1", "temp-1"]);
    expect(within(rows[0] as HTMLElement).getByText(/privileged/)).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByText("Dormant")).toBeInTheDocument();
    expect(within(rows[2] as HTMLElement).getByText("Suspended")).toBeInTheDocument();
    expect(within(rows[2] as HTMLElement).getByRole("button", { name: "Ask to restore temp-1" })).toBeInTheDocument();
    const grants = screen.getByRole("table", { name: "Emergency access grants" });
    expect(within(grants).getByText(/Patient unreachable/)).toBeInTheDocument();
    expect(within(grants).getByText(/pending, due/)).toBeInTheDocument();
    expect(within(grants).getByText(/Entry 41 at .*referral\.read/)).toBeInTheDocument();
    expect(screen.getByText(/The sign-off is overdue/)).toBeInTheDocument();
    expect(screen.getByText("Roles are granted and removed in the identity provider.")).toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("only offers End on a running grant and Review on one that is over and unreviewed", async () => {
    const m = mockFetch({ [REPORT_URL]: { body: report() } });
    await signedInApp(m.fetch, "#/access");
    await screen.findByRole("table", { name: "Emergency access grants" });
    expect(screen.getByRole("button", { name: "End bg-000000000002" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "End bg-000000000001" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Review bg-000000000001" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review bg-000000000002" })).not.toBeInTheDocument();
  });

  it("suspends a person with a reason, says the identity provider must also be updated, then reloads", async () => {
    let reads = 0;
    const m = mockFetch({
      [REPORT_URL]: () => ({ body: report(reads++ === 0 ? {} : { totals: { ...report().totals, suspended: 2 } }) }),
      "POST /api/v1/access/subjects/coord-1/suspend": { status: 200, body: SUSPENDED },
    });
    const user = await signedInApp(m.fetch, "#/access");
    await user.click(await screen.findByRole("button", { name: "Suspend coord-1" }));
    expect(screen.getByText(/Also remove or disable them in the identity provider/)).toBeInTheDocument();
    const submit = screen.getByRole("button", { name: "Suspend now" });
    expect(submit).toBeDisabled();
    await user.type(screen.getByLabelText("Reason for suspending coord-1"), "Left the organization");
    await user.click(submit);
    expect(await screen.findByText("coord-1 is suspended and is denied on their next request.")).toBeInTheDocument();
    expect(m.calls.find((c) => c.method === "POST")?.body).toEqual({ reason: "Left the organization" });
    await screen.findByText(/2 suspended/);
    expect(reads).toBe(2);
  });

  it("asking to restore a suspended person does not restore them, and says a different administrator must approve", async () => {
    const m = mockFetch({
      [REPORT_URL]: { body: report() },
      "POST /api/v1/access/subjects/temp-1/restore": { body: { subject: "temp-1", suspended: true, restore_state: "pending_approval", requested_by: "admin-1" } },
    });
    const user = await signedInApp(m.fetch, "#/access");
    await user.click(await screen.findByRole("button", { name: "Ask to restore temp-1" }));
    expect(await screen.findByText("temp-1 stays suspended until a different administrator approves.")).toBeInTheDocument();
    expect(screen.queryByText("temp-1 is restored.")).not.toBeInTheDocument();
    expect(m.calls.find((c) => c.method === "POST")?.body).toBeUndefined();
  });

  const pending = () => {
    const r = report();
    return report({ principals: r.principals.map((p) => (p.subject === "temp-1" ? { ...p, restore_requested_by: "admin-1", restore_requested_at: "2026-10-21T13:30:00+00:00" } : p)) });
  };

  it("shows a waiting restoration with who asked, and offers approve and decline instead of asking again", async () => {
    const m = mockFetch({ [REPORT_URL]: { body: pending() } });
    await signedInApp(m.fetch, "#/access");
    expect(await screen.findByText("Suspended. admin-1 has asked to restore; a different administrator must approve.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve restoring temp-1" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Decline restoring temp-1" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ask to restore temp-1" })).not.toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("approves a waiting restoration", async () => {
    const m = mockFetch({
      [REPORT_URL]: { body: pending() },
      "POST /api/v1/access/subjects/temp-1/restore/approve": { body: { subject: "temp-1", suspended: false } },
    });
    const user = await signedInApp(m.fetch, "#/access");
    await user.click(await screen.findByRole("button", { name: "Approve restoring temp-1" }));
    expect(await screen.findByText("temp-1 is restored.")).toBeInTheDocument();
  });

  it("declines a waiting restoration and says the person stays suspended", async () => {
    const m = mockFetch({
      [REPORT_URL]: { body: pending() },
      "POST /api/v1/access/subjects/temp-1/restore/cancel": { body: { subject: "temp-1", suspended: true, restore_state: "none" } },
    });
    const user = await signedInApp(m.fetch, "#/access");
    await user.click(await screen.findByRole("button", { name: "Decline restoring temp-1" }));
    expect(await screen.findByText("The request to restore temp-1 was withdrawn. They stay suspended.")).toBeInTheDocument();
  });

  it("shows the API's refusal when the same administrator tries to approve their own request", async () => {
    const m = mockFetch({
      [REPORT_URL]: { body: pending() },
      "POST /api/v1/access/subjects/temp-1/restore/approve": err(403, "authorization_denied", "a different administrator must approve this restoration"),
    });
    const user = await signedInApp(m.fetch, "#/access");
    await user.click(await screen.findByRole("button", { name: "Approve restoring temp-1" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("a different administrator must approve this restoration");
  });

  it("shows the API's refusal in words, and keeps the form so nothing typed is lost", async () => {
    const m = mockFetch({
      [REPORT_URL]: { body: report() },
      "POST /api/v1/access/subjects/admin-1/suspend": err(403, "authorization_denied", "you cannot suspend yourself"),
    });
    const user = await signedInApp(m.fetch, "#/access");
    await user.click(await screen.findByRole("button", { name: "Suspend admin-1" }));
    await user.type(screen.getByLabelText("Reason for suspending admin-1"), "Testing the guard");
    await user.click(screen.getByRole("button", { name: "Suspend now" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The change was not made: you cannot suspend yourself");
    expect(screen.getByLabelText("Reason for suspending admin-1")).toHaveValue("Testing the guard");
  });

  it("an inappropriate finding cannot be submitted without a comment; an appropriate one can", async () => {
    const m = mockFetch({
      [REPORT_URL]: { body: report() },
      "POST /api/v1/access/break-glass/bg-000000000001/review": { body: report().break_glass[0] },
    });
    const user = await signedInApp(m.fetch, "#/access");
    await user.click(await screen.findByRole("button", { name: "Review bg-000000000001" }));
    const submit = screen.getByRole("button", { name: "Record review" });
    expect(submit).toBeEnabled();
    await user.click(screen.getByRole("radio", { name: "Inappropriate" }));
    expect(submit).toBeDisabled();
    await user.type(screen.getByLabelText("Comment (required if inappropriate)"), "No emergency existed");
    expect(submit).toBeEnabled();
    await user.clear(screen.getByLabelText("Comment (required if inappropriate)"));
    await user.click(screen.getByRole("radio", { name: "Appropriate" }));
    await user.click(submit);
    expect(await screen.findByText("Review of bg-000000000001 recorded.")).toBeInTheDocument();
    expect(m.calls.find((c) => c.method === "POST")?.body).toEqual({ outcome: "appropriate", comment: "" });
  });

  it("ends a running grant", async () => {
    const m = mockFetch({
      [REPORT_URL]: { body: report() },
      "POST /api/v1/access/break-glass/bg-000000000002/end": { body: report().break_glass[1] },
    });
    const user = await signedInApp(m.fetch, "#/access");
    await user.click(await screen.findByRole("button", { name: "End bg-000000000002" }));
    expect(await screen.findByText("Emergency access bg-000000000002 has ended.")).toBeInTheDocument();
  });

  it("signs off the report by its digest, and shows why it was refused when it was", async () => {
    let refuse = true;
    const m = mockFetch({
      [REPORT_URL]: { body: report() },
      "POST /api/v1/access/attestations": () =>
        refuse
          ? err(409, "version_conflict", "a break-glass review is overdue")
          : { status: 201, body: { id: "att-1", attested_by: "priv-1", attested_at: "2026-10-21T14:00:00+00:00", report_digest: DIGEST, audit_seq: 50 } },
    });
    const user = await signedInApp(m.fetch, "#/access");
    await user.type(await screen.findByLabelText("Comment (optional)"), "Reviewed with the security lead");
    await user.click(screen.getByRole("button", { name: "Sign off report" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The change was not made: a break-glass review is overdue");
    refuse = false;
    await user.click(screen.getByRole("button", { name: "Sign off report" }));
    expect(await screen.findByText("Report signed off. Reference att-1.")).toBeInTheDocument();
    const posts = m.calls.filter((c) => c.method === "POST");
    expect(posts.at(-1)?.body).toEqual({ report_digest: DIGEST, comment: "Reviewed with the security lead" });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("explains a refusal for a role that may not read the report", async () => {
    const m = mockFetch({ [REPORT_URL]: err(403, "authorization_denied") });
    await signedInApp(m.fetch, "#/access");
    expect(await screen.findByText("Your role is not permitted to do this.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("disables every change while offline", async () => {
    const m = mockFetch({ [REPORT_URL]: { body: report() } });
    await signedInApp(m.fetch, "#/access");
    await screen.findByRole("table", { name: "People seen" });
    setOnline(false);
    await waitFor(() => expect(screen.getByRole("button", { name: "Suspend coord-1" })).toBeDisabled());
    expect(screen.getByRole("button", { name: "Sign off report" })).toBeDisabled();
    expect(screen.getAllByText("Access changes are unavailable while offline.").length).toBeGreaterThan(0);
    setOnline(true);
  });
});

describe("emergency access", () => {
  const GRANT = { ...report().break_glass[1], id: "bg-0000000000aa", expires_at: "2026-10-21T15:00:00+00:00" };

  it("needs a real reason and a sensible duration, takes access, then ends it", async () => {
    const m = mockFetch({
      "POST /api/v1/access/break-glass": { status: 201, body: GRANT },
      "POST /api/v1/access/break-glass/bg-0000000000aa/end": { body: { ...GRANT, state: "ended" } },
    });
    const user = await signedInApp(m.fetch, "#/emergency-access");
    expect(await screen.findByRole("heading", { name: "Emergency access" })).toBeInTheDocument();
    expect(screen.getByText(/Do not enter patient identifiers/)).toBeInTheDocument();
    await expectNoA11yViolations();
    const submit = screen.getByRole("button", { name: "Take emergency access" });
    expect(submit).toBeDisabled();
    await user.type(screen.getByLabelText(/Why normal access is not enough/), "too short");
    expect(submit).toBeDisabled();
    await user.type(screen.getByLabelText(/Why normal access is not enough/), " now and longer");
    const minutes = screen.getByLabelText(/Minutes/);
    await user.clear(minutes);
    await user.type(minutes, "500");
    expect(submit).toBeDisabled();
    await user.clear(minutes);
    await user.type(minutes, "30");
    expect(submit).toBeEnabled();
    await user.click(submit);
    expect(await screen.findByText(/Emergency access bg-0000000000aa is active until/)).toBeInTheDocument();
    expect(m.calls.find((c) => c.method === "POST")?.body).toEqual({ reason: "too short now and longer", minutes: 30 });
    expect(screen.queryByRole("button", { name: "Take emergency access" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "End emergency access" }));
    expect(await screen.findByText("Emergency access bg-0000000000aa has ended.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Take emergency access" })).toBeInTheDocument();
  });

  it("shows why the API refused", async () => {
    const m = mockFetch({
      "POST /api/v1/access/break-glass": err(403, "authorization_denied", "your role may not take emergency access"),
    });
    const user = await signedInApp(m.fetch, "#/emergency-access");
    await user.type(await screen.findByLabelText(/Why normal access is not enough/), "Patient cannot be reached otherwise");
    await user.click(screen.getByRole("button", { name: "Take emergency access" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The change was not made: your role may not take emergency access");
  });

  it("cannot be taken twice by a double click", async () => {
    let release: (() => void) | undefined;
    const gate = new Promise<void>((r) => (release = r));
    const calls: string[] = [];
    const m = mockFetch({
      "POST /api/v1/access/break-glass": () => {
        calls.push("post");
        return { status: 201, body: GRANT };
      },
    });
    const slow = (async (...a: Parameters<typeof fetch>) => {
      await gate;
      return m.fetch(...a);
    }) as typeof fetch;
    const user = await signedInApp(slow, "#/emergency-access");
    await user.type(await screen.findByLabelText(/Why normal access is not enough/), "Patient cannot be reached otherwise");
    const button = screen.getByRole("button", { name: "Take emergency access" });
    await user.click(button);
    await user.click(button);
    release?.();
    await screen.findByText(/is active until/);
    expect(calls).toEqual(["post"]);
  });
});
