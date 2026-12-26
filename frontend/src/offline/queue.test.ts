import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LeaseGrant, SyncResult, Visit } from "../api/types";
import { NOTE_MAX, OfflineError, OfflineQueue, VISIT_FIELDS } from "./queue";

const T0 = Date.parse("2026-10-21T12:00:00Z");
const iso = (ms: number) => new Date(ms).toISOString();

const grant = (over: Partial<LeaseGrant> = {}): LeaseGrant => ({
  lease_token: "lease-1",
  expires_at: iso(T0 + 8 * 3600_000),
  allowed_actions: ["check_in", "check_out", "visit_note"],
  denied_actions: ["referral.read"],
  ...over,
});

const visit = (id: string, over: Partial<Visit> = {}): Visit => ({
  appointment_id: id,
  referral_id: `R-${id}`,
  start: iso(T0 + 3600_000),
  end: iso(T0 + 2 * 3600_000),
  state: "source_confirmed",
  assignment_version: 1,
  ...over,
});

const result = (id: string, status: SyncResult["status"]): SyncResult => ({
  client_event_id: id,
  status,
  code: status === "conflict" ? "assignment_changed" : null,
  detail: status,
  occurred_at: iso(T0),
  requires_reauth: false,
  applied: status === "accepted",
});

function started(visits: Visit[] = [visit("A-1"), visit("A-2", { state: "checked_in" })], g = grant()) {
  const q = new OfflineQueue();
  q.start(g, visits);
  return q;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(T0);
});
afterEach(() => vi.useRealTimers());

describe("offline queue", () => {
  it("keeps only the whitelisted visit fields, whatever the API sends", () => {
    const q = new OfflineQueue();
    q.start(grant(), [{ ...visit("A-1"), patient_name: "Not allowed", address: "1 Main St" } as unknown as Visit]);
    const v = q.snapshot().visits[0] as unknown as Record<string, unknown>;
    expect(Object.keys(v).sort()).toEqual([...VISIT_FIELDS].sort());
  });

  it("records only actions the lease allows, for loaded visits, in states that permit them", () => {
    const q = started();
    expect(q.canRecord("check_in", "A-1")).toBe(true);
    expect(q.canRecord("check_out", "A-1")).toBe(false);
    expect(q.canRecord("check_out", "A-2")).toBe(true);
    expect(() => q.record("check_out", "A-1")).toThrow(expect.objectContaining({ code: "bad_state" }));
    expect(() => q.record("check_in", "NOPE")).toThrow(expect.objectContaining({ code: "unknown_visit" }));
    expect(() => q.record("referral.read" as never, "A-1")).toThrow(expect.objectContaining({ code: "not_allowed" }));
    const narrow = started([visit("A-1")], grant({ allowed_actions: ["visit_note"] }));
    expect(narrow.canRecord("check_in", "A-1")).toBe(false);
    expect(() => narrow.record("check_in", "A-1")).toThrow(OfflineError);
  });

  it("ignores allowed actions it does not know", () => {
    const q = started([visit("A-1")], grant({ allowed_actions: ["check_in", "delete_everything"] }));
    expect(() => q.record("delete_everything" as never, "A-1")).toThrow(expect.objectContaining({ code: "not_allowed" }));
  });

  it("applies queued check-in and check-out to the state it shows, one step at a time", () => {
    const q = started();
    q.record("check_in", "A-1");
    expect(q.effectiveState("A-1")).toBe("checked_in");
    expect(() => q.record("check_in", "A-1")).toThrow(expect.objectContaining({ code: "bad_state" }));
    q.record("check_out", "A-1");
    expect(q.effectiveState("A-1")).toBe("documentation_pending");
    expect(q.canRecord("check_out", "A-1")).toBe(false);
  });

  it("lets the clinician check out of a disputed visit, once", () => {
    const q = started([visit("A-3", { state: "unresolved" })]);
    expect(q.canRecord("check_in", "A-3")).toBe(false);
    q.record("check_out", "A-3");
    expect(q.canRecord("check_out", "A-3")).toBe(false);
  });

  it("sends one event at a time after a refused batch, until the queue is empty", () => {
    const q = started();
    const a = q.record("check_in", "A-1");
    const b = q.record("check_out", "A-2");
    q.sendOneByOne();
    expect(q.nextBatch()?.events.map((e) => e.client_event_id)).toEqual([a.client_event_id]);
    q.fail([a], "validation_error", "m");
    expect(q.nextBatch()?.events.map((e) => e.client_event_id)).toEqual([b.client_event_id]);
    q.settle([result(b.client_event_id, "accepted")]);
    q.record("visit_note", "A-1", "x");
    q.record("visit_note", "A-1", "y");
    expect(q.nextBatch()?.events).toHaveLength(2);
  });

  it("stamps each event with its own time and ids, and sends exactly the whitelisted fields", () => {
    const q = started();
    const a = q.record("check_in", "A-1");
    vi.setSystemTime(T0 + 60_000);
    const b = q.record("visit_note", "A-2", "  Running late  ");
    expect(a.occurred_at).toBe(iso(T0));
    expect(b.occurred_at).toBe(iso(T0 + 60_000));
    expect(b.payload).toEqual({ text: "Running late" });
    expect(a.client_event_id).not.toBe(b.client_event_id);
    expect(Object.keys(a).sort()).toEqual(["action", "appointment_id", "base_assignment_version", "client_event_id", "occurred_at", "payload"]);
    const batch = q.nextBatch();
    expect(batch?.leaseToken).toBe("lease-1");
    expect(batch?.deviceId).toMatch(/^web-[0-9a-f]{12}$/);
    expect(batch?.events.map((e) => e.client_event_id)).toEqual([a.client_event_id, b.client_event_id]);
  });

  it("refuses empty, long and misplaced notes", () => {
    const q = started();
    expect(() => q.record("visit_note", "A-1", "   ")).toThrow(expect.objectContaining({ code: "bad_note" }));
    expect(() => q.record("visit_note", "A-1", "x".repeat(NOTE_MAX + 1))).toThrow(expect.objectContaining({ code: "bad_note" }));
    expect(() => q.record("check_in", "A-1", "free text")).toThrow(expect.objectContaining({ code: "bad_note" }));
    q.record("visit_note", "A-1", "x".repeat(NOTE_MAX));
    expect(q.snapshot().pending).toHaveLength(1);
  });

  it("does not record before a lease is taken", () => {
    expect(() => new OfflineQueue().record("check_in", "A-1")).toThrow(expect.objectContaining({ code: "no_lease" }));
  });

  it("refuses a lease that has already ended", () => {
    const q = new OfflineQueue();
    expect(() => q.start(grant({ expires_at: iso(T0 - 1000) }), [visit("A-1")])).toThrow(expect.objectContaining({ code: "lease_ended" }));
    expect(() => q.start(grant({ expires_at: "not a date" }), [visit("A-1")])).toThrow(OfflineError);
    expect(q.snapshot().hasLease).toBe(false);
  });

  it("drops the cached visits when the lease ends and takes no more events, but keeps what is unsent", () => {
    const q = started();
    q.record("check_in", "A-1");
    vi.advanceTimersByTime(8 * 3600_000 + 1);
    const s = q.snapshot();
    expect(s.leaseEnded).toBe(true);
    expect(s.visits).toEqual([]);
    expect(s.pending).toHaveLength(1);
    expect(() => q.record("visit_note", "A-1", "late")).toThrow(expect.objectContaining({ code: "lease_ended" }));
    expect(q.nextBatch()?.leaseToken).toBe("lease-1"); // still sent under the lease it was recorded under
  });

  it("forgets the lease once an ended lease has nothing left to send", () => {
    const q = started();
    const e = q.record("check_in", "A-1");
    vi.advanceTimersByTime(8 * 3600_000 + 1);
    q.settle([result(e.client_event_id, "accepted")]);
    expect(q.snapshot().hasLease).toBe(false);
    expect(q.nextBatch()).toBeNull();
  });

  it("will not take a new lease while events are waiting", () => {
    const q = started();
    q.record("check_in", "A-1");
    expect(() => q.start(grant({ lease_token: "lease-2" }), [visit("A-1")])).toThrow(expect.objectContaining({ code: "not_allowed" }));
    expect(q.nextBatch()?.leaseToken).toBe("lease-1");
  });

  it("settles per event: accepted moves the visit on, a conflict is kept for the person and not retried, the rest keep waiting", () => {
    const q = started([visit("A-1"), visit("A-2", { state: "checked_in" }), visit("A-3")]);
    const a = q.record("check_in", "A-1");
    const b = q.record("check_out", "A-2");
    const c = q.record("check_in", "A-3");
    q.settle([result(a.client_event_id, "accepted"), result(b.client_event_id, "conflict")]);
    const s = q.snapshot();
    expect(s.pending.map((e) => e.client_event_id)).toEqual([c.client_event_id]);
    expect(s.problems).toHaveLength(1);
    expect(s.problems[0]).toMatchObject({ status: "conflict", code: "assignment_changed" });
    expect(s.visits.find((v) => v.appointment_id === "A-1")?.state).toBe("checked_in");
    expect(s.visits.find((v) => v.appointment_id === "A-2")?.state).toBe("checked_in"); // the server's record stands
    expect(q.nextBatch()?.events.map((e) => e.client_event_id)).toEqual([c.client_event_id]);
    q.dismissProblem(b.client_event_id);
    expect(q.snapshot().problems).toEqual([]);
  });

  it("turns events the server refused outright into problems rather than retrying them", () => {
    const q = started();
    const a = q.record("check_in", "A-1");
    q.fail([a], "lease_expired", "The lease has ended.");
    expect(q.snapshot().pending).toEqual([]);
    expect(q.snapshot().problems[0]).toMatchObject({ code: "lease_expired", detail: "The lease has ended." });
  });

  it("sends at most one batch at a time", () => {
    const q = started([visit("A-1")]);
    for (let i = 0; i < 150; i++) q.record("visit_note", "A-1", `note ${i}`);
    expect(q.nextBatch()?.events).toHaveLength(100);
  });

  it("hands out a new snapshot on every change and none otherwise, and tells subscribers", () => {
    const q = started();
    const before = q.snapshot();
    expect(q.snapshot()).toBe(before);
    const seen = vi.fn();
    const off = q.subscribe(seen);
    q.record("check_in", "A-1");
    expect(seen).toHaveBeenCalledTimes(1);
    expect(q.snapshot()).not.toBe(before);
    off();
    q.record("visit_note", "A-1", "x");
    expect(seen).toHaveBeenCalledTimes(1);
  });

  it("purge forgets the lease, visits, events and problems, and stops the lease timer", () => {
    const q = started();
    const a = q.record("check_in", "A-1");
    q.fail([a], "x", "y");
    q.record("visit_note", "A-2", "n");
    q.purge();
    const s = q.snapshot();
    expect([s.hasLease, s.visits.length, s.pending.length, s.problems.length, s.verifiedAt]).toEqual([false, 0, 0, 0, null]);
    expect(q.nextBatch()).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("writes nothing to browser storage", () => {
    const q = started();
    q.record("visit_note", "A-1", "private words");
    expect(JSON.stringify({ ...localStorage })).not.toContain("private words");
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("private words");
  });
});
