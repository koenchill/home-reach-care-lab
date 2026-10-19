// Response shapes for the endpoints the UI uses. The API contract (paths and request bodies) is pinned by
// `schema.d.ts`, generated from docs/openapi.json; most responses are free-form objects in the schema, so these
// interfaces are hand-written and kept small. `client.test.ts` checks every path used here exists in the contract.
import type { components } from "./schema";

export type BookRequest = components["schemas"]["BookIn"];

export interface QueueItem {
  id: string;
  service: string;
  state: string;
  service_priority: number;
  waiting_days: number;
  next_action: string;
  hold_reason: string | null;
  why_blocked?: { missing: string[]; expired: string[]; hold_reason: string | null };
}

export interface Workspace {
  summary: { counts_by_state: Record<string, number>; denominator: number; window: string; stale_holds: string[] };
  queue: QueueItem[];
  queue_order: string;
  as_of: string;
}

export interface ReferralDetail extends QueueItem {
  region: string;
  language: string;
  version: number;
  readiness: { ready: boolean; missing: string[]; expired: string[]; next_expiry: string | null };
}

export interface Slot {
  clinician_id: string;
  start: string;
  end: string;
  interpreter_pool: string | null;
}

export interface Slots {
  referral_id: string;
  referral_version: number;
  ready: boolean;
  slots: Slot[];
  blocked_reasons: string[];
  explanation: string[];
}

export interface BookResult {
  appointment: { id: string; state: string; display_state: string };
  message: string;
}

export interface SupportScore {
  score_id: string;
  probability: number;
  above_operating_point: boolean;
  model_version: string;
  feature_version: string;
  inputs: Record<string, number>;
  computed_at: string;
  expires_at: string;
  demo_only: boolean;
  caveats: string[];
}

export interface Downtime {
  generated_at: string;
  printable: string;
  rows: { time_local: string; clinician_id: string; referral_id: string; state: string; appointment_id: string }[];
}
