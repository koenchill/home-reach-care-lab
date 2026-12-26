// Response shapes for the endpoints the UI uses. The API contract (paths and request bodies) is pinned by
// `schema.d.ts`, generated from docs/openapi.json; most responses are free-form objects in the schema, so these
// interfaces are hand-written and kept small. `client.test.ts` checks every path used here exists in the contract.
import type { components } from "./schema";

export type BookRequest = components["schemas"]["BookIn"];
export type BreakGlassRequest = components["schemas"]["BreakGlassIn"];
export type ReviewRequest = components["schemas"]["ReviewIn"];
export type IdentityDecision = components["schemas"]["IdentityDecisionIn"];
export type LegalHoldIn = components["schemas"]["LegalHoldIn"];
export type LegalHoldReleaseIn = components["schemas"]["LegalHoldReleaseIn"];

export interface LegalHold {
  id: string;
  scope_kind: string;
  scope_ref: string | null;
  matter_ref: string;
  placed_by: string;
  placed_at: string;
  active: boolean;
  released_by: string | null;
  released_at: string | null;
  release_ref: string | null;
}

export interface LegalHoldPage {
  items: LegalHold[];
  next_cursor: string | null;
}

export interface IdentityReviewItem {
  id: string;
  referral_id: string;
  reason: string;
  status: string;
  created_at: string;
  guidance: string;
}

export interface IdentityReviewPage {
  items: IdentityReviewItem[];
  next_cursor: string | null;
}

export interface ReconciliationReport {
  as_of: string;
  inbound_events_by_status: Record<string, number>;
  inbound_denominator: number;
  referral_discrepancies: {
    created_at_source_missing_locally: string[];
    local_without_source_event: string[];
  };
  outbox_by_status: Record<string, number>;
  dead_letter_count: number;
  appointments_by_state: Record<string, number>;
  unresolved: { appointment_id: string; age_hours: number; sla_breached: boolean; latest_finding: string | null }[];
  /** Visits cancelled or moved here whose booking the source has not let go. `needs_person` when it refused or never answered. */
  awaiting_source_release: { appointment_id: string; start: string; state: string; needs_person: boolean; latest_finding: string | null }[];
  identity_reviews_pending: number;
  note: string;
}

export interface DisclosureItem {
  disclosed_to: string;
  purpose: string;
  at: string;
  by: string;
}

export interface DisclosurePage {
  patient_ref: string;
  items: DisclosureItem[];
  next_cursor: string | null;
  /** What the log covers and what it does not. */
  recorded: string[];
  not_recorded: string[];
}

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
  /** The queue is one page of the open referrals; `next_cursor` is null on the last page. */
  page: { limit: number; returned: number; total_open: number; next_cursor: string | null };
  queue_order: string;
  as_of: string;
}

export interface VerificationRecord {
  kind: string;
  effective_from: string;
  expires_at: string | null;
}

export interface ReferralDetail extends QueueItem {
  region: string;
  language: string;
  version: number;
  readiness: { ready: boolean; missing: string[]; expired: string[]; next_expiry: string | null };
  /** Present on the detail read. Older fixtures omit it; the page treats that as none recorded. */
  verifications?: VerificationRecord[];
}

export type VerificationIn = components["schemas"]["VerificationIn"];
export type HoldIn = components["schemas"]["HoldIn"];
export type ResumeIn = components["schemas"]["ResumeIn"];
export type FlagReviewIn = components["schemas"]["FlagReviewIn"];
export type ClinicalClearIn = components["schemas"]["ClinicalClearIn"];
export type CloseIn = components["schemas"]["CloseIn"];
export type CancelIn = components["schemas"]["CancelIn"];
export type RescheduleIn = components["schemas"]["RescheduleIn"];
export type ResolveIn = components["schemas"]["ResolveIn"];
export type OutcomeIn = components["schemas"]["OutcomeIn"];
export type CompleteVisitIn = components["schemas"]["CompleteVisitIn"];
export type NoShowIn = components["schemas"]["NoShowIn"];
export type IncompleteServiceIn = components["schemas"]["IncompleteServiceIn"];
export type CompletionIn = components["schemas"]["CompletionIn"];

/** One row of `GET /referrals`. The list view has no score. */
export interface ReferralListItem {
  id: string;
  service: string;
  state: string;
  service_priority: number;
  waiting_days: number;
  next_action: string;
  hold_reason: string | null;
}

export interface ReferralList {
  items: ReferralListItem[];
  next_cursor: string | null;
}

export type PowerIn = components["schemas"]["PowerIn"];

/** What `POST /experiments/power-calculation` returns. It does not create an experiment. */
export interface PowerResult {
  required_per_arm: number;
  assumptions: {
    baseline_rate: number;
    min_detectable_effect: number;
    alpha: number;
    power: number;
    test: string;
    equal_allocation: boolean;
  };
}

export interface ExperimentArm {
  key: string;
  label: string;
  interventions: string[];
  score_visible: boolean;
}

/** What `GET /experiments/{id}` returns. `approval_ref` is an opaque reference, not a decision by this page. */
export interface ExperimentView {
  id: string;
  title: string;
  status: string;
  arms: ExperimentArm[];
  holdout_fraction: number;
  primary_metric: string;
  required_per_arm: number;
  approval_ref: string | null;
  started_at: string | null;
  stopped_at: string | null;
}

export interface ExperimentReport {
  experiment: ExperimentView;
  assigned_by_arm: Record<string, number>;
  interventions_by_arm: Record<string, Record<string, number>>;
  sample_ratio_check: { status: string; n: number };
  progress: { smallest_arm: number; required_per_arm: number; complete: boolean };
  note: string;
}

export interface AccessRule {
  action: string;
  roles: string[];
  purposes: string[];
  data_class: string;
  require_assignment: boolean;
  max_sensitivity: string;
  machine_only: boolean;
  emergency_ok: boolean;
  notes: string;
}

/** What `GET /access/matrix` returns. The default is deny. */
export interface AccessMatrix {
  version: string;
  default: string;
  rules: AccessRule[];
}

/** One row of `GET /audit`. Details, hashes and key ids are not on this response. */
export interface AuditRow {
  seq: number;
  ts: string;
  kind: string;
  actor: string;
  action: string;
  object: string | null;
  purpose: string;
  result: string;
}

export interface AuditPage {
  items: AuditRow[];
  next_cursor: string | null;
}

/** What `GET /appointments/{id}` returns. Free-form in the API document; these are the fields the page uses. */
export interface AppointmentView {
  id: string;
  referral_id: string;
  clinician_id: string;
  start: string;
  state: string;
  display_state: string;
  version: number;
}

export interface AppointmentList {
  items: AppointmentView[];
}

/** What `GET /visits/{id}/notes` returns, oldest first. `occurred_at` is the device's time; `recorded_at` is when the server got it. */
export interface VisitNotes {
  items: { occurred_at: string; recorded_at: string; by: string; text: string }[];
}

/** One referral state change. The written reason and the evidence are not in this response. */
export interface StateChange {
  seq: number;
  at: string;
  from_state: string | null;
  to_state: string;
  command: string;
  actor: string;
}

export interface StateHistory {
  items: StateChange[];
}

/** What `POST /appointments/{id}/cancel` returns. `message` is the service's reply, including when capacity is released. */
export interface CancelResult {
  appointment: AppointmentView;
  message: string;
  referral_reopened?: boolean;
}

/** What `POST /appointments/{id}/reschedule` returns. The replacement is a pending reservation. */
export interface RescheduleResult {
  appointment: AppointmentView;
  replacement: AppointmentView;
  message: string;
}

/** What `POST /appointments/{id}/resolve` returns. */
export interface OutcomeView {
  appointment_id: string;
  state: string;
  version: number;
}

export interface ResolveResult {
  appointment: AppointmentView;
  message: string;
  referral_reopened?: boolean;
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

/** What `POST /schedule-proposals` returns. A proposal is not a reservation and booking does not use `proposal_id`. */
export interface ProposalSlot extends Slot {
  proposal_id: string;
  expected_referral_version: number;
}

export interface Proposals {
  referral_id: string;
  referral_version: number;
  label: string;
  ready: boolean;
  slots: ProposalSlot[];
  blocked_reasons: string[];
  explanation: string[];
}

export interface BookResult {
  appointment: { id: string; state: string; display_state: string };
  message: string;
  /** Present when the service created an outbox job. Status is not confirmation of the visit. */
  job?: { id: string; status: string };
}

export interface OutboxJob {
  id: string;
  topic: string;
  status: string;
  attempts: number;
  created_at: string;
}

export interface DegradedMode {
  dependency: string;
  condition: string;
  continues: string[];
  stops: string[];
  staff_message: string;
  owner_role: string;
  recovery_check: string;
  never: string[];
}

export interface DegradedModes {
  current: { scoring: string };
  modes: DegradedMode[];
}

/** One human gate. `status` is open. This object is not a signature. */
export interface HumanGate {
  id: string;
  title: string;
  phase: string;
  accountable_role: string;
  status: string;
  code_ready: string;
  held: string;
}

export interface HumanGates {
  open_count: number;
  signed_count: number;
  gates: HumanGate[];
}

/** One roadmap row whose human part is still open. This object does not close it. */
export interface OpenWorkRow {
  id: string;
  repo_does: string;
  stays_open: string;
  status: string;
}

export interface OpenWork {
  open_count: number;
  signed_count: number;
  rows: OpenWorkRow[];
}

/** One decision a person still has to make. `status` is open. This object is not that decision. */
export interface DecisionPacket {
  order: number;
  gates: string;
  who: string;
  action: string;
  written: string;
  held: string;
  status: string;
}

export interface DecisionPackets {
  open_count: number;
  signed_count: number;
  packets: DecisionPacket[];
}

export interface RecoveryEpochView {
  epoch: number;
  stored: number;
  configured_floor: number;
  behind: boolean;
}

/** The fields the staff page shows. The file has more; subgroup tables are not rendered. */
export interface EvaluationReport {
  synthetic?: boolean;
  plain_language?: string;
  limitations?: string[];
  schema?: string;
}

export interface DriftRow {
  psi: number;
  level: string;
}

export interface ModelMonitoring {
  model_version: string;
  approval_status: string;
  demo_only: boolean;
  model_expires_at: string;
  display_mode: string;
  windows: { baseline_days: number; recent_days: number };
  drift: {
    status: string;
    baseline_n: number;
    recent_n: number;
    features: Record<string, DriftRow>;
    score: DriftRow | null;
    overall: string;
    note?: string;
    recommendation?: string;
  };
  thresholds: { psi_watch: number; psi_action: number; min_window: number };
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

// Access governance (ID-4). Free text in `reason` and `comment` is shown to reviewers and never enters the audit chain.
export interface BreakGlassUse {
  audit_seq: number;
  at: string;
  action: string;
  object: string | null;
}

export interface BreakGlassGrant {
  id: string;
  subject: string;
  roles: string[];
  reason: string;
  state: "active" | "ended" | "expired";
  granted_at: string;
  expires_at: string;
  ended_at: string | null;
  ended_by: string | null;
  use_count: number;
  last_used_at: string | null;
  review: {
    status: "open" | "pending" | "overdue" | "reviewed";
    due_at: string | null;
    outcome: "appropriate" | "inappropriate" | null;
    by: string | null;
    at: string | null;
    comment: string | null;
  };
  uses?: BreakGlassUse[];
  uses_truncated?: boolean;
}

export interface AccessPrincipal {
  subject: string;
  roles: string[];
  privileged: boolean;
  first_seen_at: string | null;
  last_seen_at: string | null;
  dormant: boolean;
  suspended: boolean;
  suspended_at: string | null;
  suspended_by: string | null;
  /** Set while a restoration waits for a second administrator. */
  restore_requested_by: string | null;
  restore_requested_at: string | null;
  /** Dual control: a suspension holds at once, and a person in the other access role confirms it, or it is flagged. Null if not suspended. */
  suspension_confirmation: "confirmed" | "pending" | "overdue" | null;
  suspension_confirmed_by: string | null;
  suspension_confirmed_at: string | null;
  suspension_confirm_by: string | null;
}

export type AttestationState = "signed" | "pending_countersignature" | "countersigned" | "withdrawn" | "expired";

export interface AccessReport {
  window_days: number;
  as_of: string;
  digest: string;
  totals: {
    subjects: number;
    privileged: number;
    dormant: number;
    suspended: number;
    suspensions_unconfirmed: number;
    suspensions_unconfirmed_overdue: number;
    break_glass_grants: number;
    break_glass_uses: number;
    reviews_pending: number;
    reviews_overdue: number;
    reviews_inappropriate: number;
  };
  principals: AccessPrincipal[];
  break_glass: BreakGlassGrant[];
  attestation: {
    last_attested_at: string | null;
    last_attested_by: string | null;
    /** The second person. Null for a sign-off from before dual control. A review counts as signed off only once this is set. */
    last_countersigned_by: string | null;
    due_again_at: string | null;
    overdue: boolean;
    every_days: number;
    /** A first signature waiting for someone in the other access role. */
    pending: { id: string; signed_by: string; signed_at: string; valid_until: string; needs_role: string } | null;
    recent: Attestation[];
  };
  limits: string[];
}

export interface SubjectState {
  subject: string;
  suspended: boolean;
  restore_state?: "pending_approval" | "none";
  requested_by?: string | null;
  confirmation?: "confirmed" | "pending" | "overdue" | null;
  confirm_by?: string | null;
  confirm_by_role?: string;
  confirmed_by?: string | null;
  note?: string;
}

export interface Attestation {
  id: string;
  state: AttestationState;
  attested_by: string;
  attested_at: string;
  report_digest: string;
  audit_seq: number | null;
  valid_until: string | null;
  needs_role: string | null;
  countersigned_by: string | null;
  countersigned_at: string | null;
  countersigned_digest: string | null;
  same_report: boolean | null;
  withdrawn_by: string | null;
  withdrawn_at: string | null;
}

// Offline work (INT-7). The schedule carries the fewest fields the screen needs; the queue keeps no more than these.
export type OfflineAction = "check_in" | "check_out" | "visit_note";

export interface LeaseGrant {
  lease_token: string;
  expires_at: string;
  allowed_actions: string[];
  denied_actions: string[];
}

export interface Visit {
  appointment_id: string;
  referral_id: string;
  start: string;
  end: string;
  state: string;
  assignment_version: number;
}

export interface Schedule {
  generated_at: string;
  fields: string[];
  visits: Visit[];
}

export interface QueuedEvent {
  client_event_id: string;
  action: OfflineAction;
  appointment_id: string;
  occurred_at: string;
  base_assignment_version: number;
  payload: { text?: string };
}

export interface SyncResult {
  client_event_id: string;
  status: "accepted" | "accepted_unverified" | "conflict" | "rejected";
  code: string | null;
  detail: string;
  occurred_at: string;
  requires_reauth: boolean;
  applied: boolean;
}

export interface SyncResponse {
  results: SyncResult[];
  policy: string;
}

export type SafetyLevel = "primary" | "backup" | "welfare_check" | "acknowledged" | "closed";
export type SafetyOutcome = "safe" | "unreachable_escalated" | "emergency_called";

export interface SafetyAlert {
  id: string;
  state: "open" | "acknowledged" | "closed";
  level: SafetyLevel;
  /** Who should be responding now: a role while the alert is waiting, the welfare-check protocol last. Null once acknowledged or closed. */
  respond_now: string | null;
  appointment_id: string;
  clinician_id: string;
  last_known_location_ref: string;
  planned_end: string;
  raised_at: string;
  minutes_open: number;
  primary: string;
  backup: string;
  welfare_check_route: string;
  acknowledged_by: string | null;
  acknowledged_at: string | null;
  disposition: SafetyOutcome | null;
  disposition_note: string | null;
  disposition_by: string | null;
  closed_at: string | null;
}

export interface SafetyAlerts {
  as_of: string;
  clocks_minutes: { grace: number; primary_ack: number; backup_ack: number };
  alerts: SafetyAlert[];
  limits: string[];
}

export interface SafetyClose {
  outcome: SafetyOutcome;
  comment: string;
}
