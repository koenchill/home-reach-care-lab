import type { OfflineAction, QueuedEvent, LeaseGrant, SyncResult, Visit } from "../api/types";

/** The offline work queue (INT-7). It lives in memory only: nothing is written to browser storage (the lint rules forbid it), so a
 *  closed or reloaded tab loses events that were not yet sent, and the screens say so. That is a deliberate first scope; a store that
 *  survives a reload needs decisions about keys, PINs and shared devices that belong to the clinical lead and device policy (H4.1).
 *
 *  What it enforces, mirroring the server (`domain/offline.py`), which stays authoritative:
 *  - only the whitelisted actions the lease allows, and only for a visit that was loaded under the lease;
 *  - only the whitelisted fields: a visit keeps exactly `VISIT_FIELDS` and an event exactly the fields below, whatever else the API returns;
 *  - events are recorded only while the lease is valid, with their own timestamp; nothing is back-dated;
 *  - the cached visits go when the lease ends, and everything goes on sign-out (`purge`). */
export const NOTE_MAX = 280; // the server's limit for an offline note
export const STALE_AFTER_MS = 30 * 60 * 1000; // the server's banner threshold
export const MAX_BATCH = 100; // the server accepts at most this many events in one sync
export const VISIT_FIELDS = ["appointment_id", "referral_id", "start", "end", "state", "assignment_version"] as const;
const KNOWN_ACTIONS: readonly OfflineAction[] = ["check_in", "check_out", "visit_note"];
const AFTER: Record<string, string> = { check_in: "checked_in", check_out: "documentation_pending" };

export type OfflineProblemCode = "no_lease" | "lease_ended" | "not_allowed" | "unknown_visit" | "bad_note" | "bad_state";

export class OfflineError extends Error {
  constructor(public readonly code: OfflineProblemCode) {
    super(code);
    this.name = "OfflineError";
  }
}

export interface Problem {
  event: QueuedEvent;
  status: string;
  code: string | null;
  detail: string;
}

export interface Snapshot {
  revision: number;
  /** A lease is held (it may have ended: then no new events are taken, but queued ones can still be sent). */
  hasLease: boolean;
  leaseEndsAt: number | null;
  leaseEnded: boolean;
  verifiedAt: number | null;
  visits: readonly Visit[];
  pending: readonly QueuedEvent[];
  problems: readonly Problem[];
}

const hex = (bytes: number): string => Array.from(crypto.getRandomValues(new Uint8Array(bytes)), (b) => b.toString(16).padStart(2, "0")).join("");

function pickVisit(v: Visit): Visit {
  const out: Record<string, unknown> = {};
  for (const k of VISIT_FIELDS) out[k] = v[k];
  return out as unknown as Visit;
}

export class OfflineQueue {
  readonly deviceId: string;
  #now: () => number;
  #lease: { token: string; endsAt: number; allowed: Set<string> } | null = null;
  #ended = false;
  #oneByOne = false;
  #visits: Visit[] = [];
  #events: QueuedEvent[] = [];
  #problems: Problem[] = [];
  #verifiedAt: number | null = null;
  #timer: ReturnType<typeof setTimeout> | null = null;
  #listeners = new Set<() => void>();
  #snap: Snapshot;
  #revision = 0;

  constructor(now: () => number = Date.now) {
    this.#now = now;
    this.deviceId = `web-${hex(6)}`;
    this.#snap = this.#build();
  }

  #build(): Snapshot {
    return Object.freeze({
      revision: this.#revision,
      hasLease: this.#lease !== null,
      leaseEndsAt: this.#lease?.endsAt ?? null,
      leaseEnded: this.#ended,
      verifiedAt: this.#verifiedAt,
      visits: Object.freeze(this.#visits.map((v) => Object.freeze({ ...v }))),
      pending: Object.freeze(this.#events.map((e) => Object.freeze({ ...e, payload: { ...e.payload } }))),
      problems: Object.freeze([...this.#problems]),
    });
  }

  #emit(): void {
    this.#revision += 1;
    this.#snap = this.#build();
    for (const l of [...this.#listeners]) l();
  }

  subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  snapshot = (): Snapshot => this.#snap;

  /** Take the lease and today's visits. Refused while events are still waiting: they were recorded under the previous lease and must be
   *  sent with it (the server only accepts an event that happened inside the lease it is sent with). */
  start(grant: LeaseGrant, visits: readonly Visit[]): void {
    if (this.#events.length > 0) throw new OfflineError("not_allowed");
    const endsAt = Date.parse(grant.expires_at);
    if (!Number.isFinite(endsAt) || endsAt <= this.#now()) throw new OfflineError("lease_ended");
    this.#clearTimer();
    this.#lease = { token: grant.lease_token, endsAt, allowed: new Set(grant.allowed_actions.filter((a) => (KNOWN_ACTIONS as readonly string[]).includes(a))) };
    this.#ended = false;
    this.#visits = visits.map(pickVisit);
    this.#verifiedAt = this.#now();
    this.#timer = setTimeout(() => this.#endLease(), Math.min(endsAt - this.#now(), 2 ** 31 - 1));
    this.#emit();
  }

  #endLease(): void {
    this.#timer = null;
    if (!this.#lease) return;
    this.#ended = true;
    this.#visits = []; // the cached schedule goes at lease end; queued events stay until sent (see settle)
    if (this.#events.length === 0) this.#lease = null;
    this.#emit();
  }

  #clearTimer(): void {
    if (this.#timer) clearTimeout(this.#timer);
    this.#timer = null;
  }

  /** The state of a visit as the device sees it: the loaded state with the queued check-in and check-out applied. */
  effectiveState(appointmentId: string): string | null {
    const visit = this.#visits.find((v) => v.appointment_id === appointmentId);
    if (!visit) return null;
    let state = visit.state;
    for (const e of this.#events) if (e.appointment_id === appointmentId && AFTER[e.action]) state = AFTER[e.action] as string;
    return state;
  }

  canRecord(action: OfflineAction, appointmentId: string): boolean {
    const state = this.#lease && !this.#ended && this.#now() < this.#lease.endsAt ? this.effectiveState(appointmentId) : null;
    if (state === null || !this.#lease?.allowed.has(action)) return false;
    return this.#fits(action, state);
  }

  /** A disputed ("unresolved") visit is only listed while the clinician is still checked in, so they can check out of it. */
  #fits(action: OfflineAction, state: string): boolean {
    if (action === "check_in") return state === "source_confirmed";
    if (action === "check_out") return state === "checked_in" || state === "unresolved";
    return true;
  }

  record(action: OfflineAction, appointmentId: string, text?: string): QueuedEvent {
    if (!this.#lease) throw new OfflineError("no_lease");
    if (this.#ended || this.#now() >= this.#lease.endsAt) throw new OfflineError("lease_ended");
    if (!this.#lease.allowed.has(action)) throw new OfflineError("not_allowed");
    const visit = this.#visits.find((v) => v.appointment_id === appointmentId);
    if (!visit) throw new OfflineError("unknown_visit");
    if (!this.#fits(action, this.effectiveState(appointmentId) ?? visit.state)) throw new OfflineError("bad_state");
    let payload: QueuedEvent["payload"] = {};
    if (action === "visit_note") {
      const note = (text ?? "").trim();
      if (note === "" || note.length > NOTE_MAX) throw new OfflineError("bad_note");
      payload = { text: note };
    } else if (text !== undefined && text !== "") {
      throw new OfflineError("bad_note");
    }
    const event: QueuedEvent = {
      client_event_id: `ev-${hex(8)}`,
      action,
      appointment_id: visit.appointment_id,
      occurred_at: new Date(this.#now()).toISOString(),
      base_assignment_version: visit.assignment_version,
      payload,
    };
    this.#events.push(event);
    this.#emit();
    return event;
  }

  /** The next events to send, with the lease they were recorded under. Null when there is nothing to send. */
  nextBatch(): { leaseToken: string; deviceId: string; events: QueuedEvent[] } | null {
    if (!this.#lease || this.#events.length === 0) return null;
    const size = this.#oneByOne ? 1 : MAX_BATCH;
    return { leaseToken: this.#lease.token, deviceId: this.deviceId, events: this.#events.slice(0, size).map((e) => ({ ...e, payload: { ...e.payload } })) };
  }

  /** The server refused a whole batch without saying which event it was about. Send the events one at a time until the queue is empty,
   *  so that only the event at fault is set aside and the others still arrive. */
  sendOneByOne(): void {
    this.#oneByOne = true;
    this.#emit();
  }

  /** Apply the server's per-event answers. Accepted events leave the queue and move the visit forward. A conflict or rejection is kept
   *  in `problems` for the clinician to resolve by phone or on paper; it is never retried or overwritten (the server is authoritative). */
  settle(results: readonly SyncResult[]): void {
    const byId = new Map(results.map((r) => [r.client_event_id, r]));
    const kept: QueuedEvent[] = [];
    for (const e of this.#events) {
      const r = byId.get(e.client_event_id);
      if (!r) {
        kept.push(e);
      } else if (r.status === "accepted" || r.status === "accepted_unverified") {
        const next = AFTER[e.action];
        const visit = this.#visits.find((v) => v.appointment_id === e.appointment_id);
        // Checking out of a disputed visit does not settle the dispute on the server, but the device has nothing more to do with it.
        if (next && visit) visit.state = next;
      } else {
        this.#problems.push({ event: e, status: r.status, code: r.code, detail: r.detail });
      }
    }
    this.#events = kept;
    if (results.length > 0) this.#verifiedAt = this.#now();
    this.#afterQueueChange();
  }

  /** The request itself was refused (not a per-event answer): keep these events as problems rather than retrying forever. */
  fail(events: readonly QueuedEvent[], code: string, detail: string): void {
    const ids = new Set(events.map((e) => e.client_event_id));
    for (const e of this.#events) if (ids.has(e.client_event_id)) this.#problems.push({ event: e, status: "rejected", code, detail });
    this.#events = this.#events.filter((e) => !ids.has(e.client_event_id));
    this.#afterQueueChange();
  }

  markVerified(): void {
    this.#verifiedAt = this.#now();
    this.#emit();
  }

  #afterQueueChange(): void {
    if (this.#events.length === 0) this.#oneByOne = false;
    if (this.#events.length === 0 && this.#ended) this.#lease = null; // nothing left to send under an ended lease
    this.#emit();
  }

  dismissProblem(eventId: string): void {
    this.#problems = this.#problems.filter((p) => p.event.client_event_id !== eventId);
    this.#emit();
  }

  /** Forget everything: lease, visits, queued events, problems. Called on sign-out and whenever the session ends. */
  purge(): void {
    this.#clearTimer();
    this.#lease = null;
    this.#ended = false;
    this.#oneByOne = false;
    this.#visits = [];
    this.#events = [];
    this.#problems = [];
    this.#verifiedAt = null;
    this.#emit();
  }
}
