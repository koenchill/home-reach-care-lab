import type {
  AccessReport,
  Attestation,
  AppointmentView,
  AppointmentList,
  StateHistory,
  BookRequest,
  BookResult,
  OutboxJob,
  CancelIn,
  CancelResult,
  RescheduleIn,
  RescheduleResult,
  ResolveIn,
  ResolveResult,
  OutcomeIn,
  OutcomeView,
  CompleteVisitIn,
  NoShowIn,
  IncompleteServiceIn,
  BreakGlassGrant,
  BreakGlassRequest,
  ClinicalClearIn,
  CloseIn,
  CompletionIn,
  Downtime,
  DisclosurePage,
  LeaseGrant,
  QueuedEvent,
  SafetyAlert,
  SafetyAlerts,
  SafetyClose,
  Schedule,
  SyncResponse,
  IdentityDecision,
  IdentityReviewPage,
  LegalHold,
  LegalHoldIn,
  LegalHoldPage,
  LegalHoldReleaseIn,
  ReconciliationReport,
  ReferralDetail,
  HoldIn,
  ResumeIn,
  FlagReviewIn,
  ReviewRequest,
  VerificationIn,
  DegradedModes,
  HumanGates,
  OpenWork,
  DecisionPackets,
  RecoveryEpochView,
  EvaluationReport,
  ModelMonitoring,
  ReferralList,
  PowerIn,
  PowerResult,
  ExperimentView,
  ExperimentReport,
  AccessMatrix,
  AuditPage,
  Slots,
  Proposals,
  SubjectState,
  SupportScore,
  VisitNotes,
  Workspace,
} from "./types";

/** Every API path the UI calls. `client.test.ts` verifies each one exists in docs/openapi.json. */
export const ENDPOINTS = {
  workspace: { method: "get", path: "/api/v1/workspace" },
  referral: { method: "get", path: "/api/v1/referrals/{referral_id}" },
  verification: { method: "post", path: "/api/v1/referrals/{referral_id}/verifications" },
  referralHold: { method: "post", path: "/api/v1/referrals/{referral_id}/holds" },
  referralResume: { method: "post", path: "/api/v1/referrals/{referral_id}/resume" },
  clinicalReview: { method: "post", path: "/api/v1/referrals/{referral_id}/clinical-review" },
  referrals: { method: "get", path: "/api/v1/referrals" },
  power: { method: "post", path: "/api/v1/experiments/power-calculation" },
  experiment: { method: "get", path: "/api/v1/experiments/{experiment_id}" },
  experimentReport: { method: "get", path: "/api/v1/experiments/{experiment_id}/report" },
  accessMatrix: { method: "get", path: "/api/v1/access/matrix" },
  audit: { method: "get", path: "/api/v1/audit" },
  clinicalClearance: { method: "post", path: "/api/v1/referrals/{referral_id}/clinical-clearance" },
  referralClose: { method: "post", path: "/api/v1/referrals/{referral_id}/close" },
  referralCompletion: { method: "post", path: "/api/v1/referrals/{referral_id}/completion" },
  slots: { method: "get", path: "/api/v1/referrals/{referral_id}/slots" },
  referralAppointments: { method: "get", path: "/api/v1/referrals/{referral_id}/appointments" },
  referralHistory: { method: "get", path: "/api/v1/referrals/{referral_id}/history" },
  proposals: { method: "post", path: "/api/v1/schedule-proposals" },
  book: { method: "post", path: "/api/v1/appointments" },
  job: { method: "get", path: "/api/v1/jobs/{job_id}" },
  degradedModes: { method: "get", path: "/api/v1/system/degraded-modes" },
  humanGates: { method: "get", path: "/api/v1/system/human-gates" },
  openWork: { method: "get", path: "/api/v1/system/open-work" },
  decisionPackets: { method: "get", path: "/api/v1/system/decision-packets" },
  recoveryEpoch: { method: "get", path: "/api/v1/system/recovery-epoch" },
  evaluation: { method: "get", path: "/api/v1/evaluation" },
  modelMonitoring: { method: "get", path: "/api/v1/monitoring/model" },
  appointment: { method: "get", path: "/api/v1/appointments/{appointment_id}" },
  appointmentCancel: { method: "post", path: "/api/v1/appointments/{appointment_id}/cancel" },
  appointmentReschedule: { method: "post", path: "/api/v1/appointments/{appointment_id}/reschedule" },
  appointmentResolve: { method: "post", path: "/api/v1/appointments/{appointment_id}/resolve" },
  appointmentOutcome: { method: "get", path: "/api/v1/appointments/{appointment_id}/outcome" },
  appointmentOutcomeRecord: { method: "post", path: "/api/v1/appointments/{appointment_id}/outcome" },
  visitComplete: { method: "post", path: "/api/v1/visits/{appointment_id}/complete" },
  visitNoShow: { method: "post", path: "/api/v1/visits/{appointment_id}/no-show" },
  visitIncomplete: { method: "post", path: "/api/v1/visits/{appointment_id}/service-incomplete" },
  visitNotes: { method: "get", path: "/api/v1/visits/{appointment_id}/notes" },
  supportScore: { method: "get", path: "/api/v1/referrals/{referral_id}/support-score" },
  downtime: { method: "get", path: "/api/v1/export/downtime-schedule" },
  accessReport: { method: "get", path: "/api/v1/access/review-report" },
  attest: { method: "post", path: "/api/v1/access/attestations" },
  countersign: { method: "post", path: "/api/v1/access/attestations/{attestation_id}/countersign" },
  withdrawAttestation: { method: "post", path: "/api/v1/access/attestations/{attestation_id}/withdraw" },
  suspend: { method: "post", path: "/api/v1/access/subjects/{subject}/suspend" },
  confirmSuspension: { method: "post", path: "/api/v1/access/subjects/{subject}/suspend/confirm" },
  restore: { method: "post", path: "/api/v1/access/subjects/{subject}/restore" },
  approveRestore: { method: "post", path: "/api/v1/access/subjects/{subject}/restore/approve" },
  cancelRestore: { method: "post", path: "/api/v1/access/subjects/{subject}/restore/cancel" },
  breakGlass: { method: "post", path: "/api/v1/access/break-glass" },
  endBreakGlass: { method: "post", path: "/api/v1/access/break-glass/{grant_id}/end" },
  reviewBreakGlass: { method: "post", path: "/api/v1/access/break-glass/{grant_id}/review" },
  legalHolds: { method: "get", path: "/api/v1/legal-holds" },
  legalHoldPlace: { method: "post", path: "/api/v1/legal-holds" },
  legalHoldRelease: { method: "post", path: "/api/v1/legal-holds/{hold_id}/release" },
  identityReviews: { method: "get", path: "/api/v1/identity-reviews" },
  reconciliationReport: { method: "get", path: "/api/v1/reconciliation/report" },
  disclosures: { method: "get", path: "/api/v1/patients/{patient_ref}/disclosures" },
  identityDecision: { method: "post", path: "/api/v1/identity-reviews/{review_id}/decision" },
  safetyAlerts: { method: "get", path: "/api/v1/safety/alerts" },
  safetyAcknowledge: { method: "post", path: "/api/v1/safety/alerts/{alert_id}/acknowledge" },
  safetyClose: { method: "post", path: "/api/v1/safety/alerts/{alert_id}/close" },
  offlineLease: { method: "post", path: "/api/v1/offline/leases" },
  offlineSchedule: { method: "get", path: "/api/v1/offline/schedule" },
  offlineSync: { method: "post", path: "/api/v1/offline-sync" },
} as const;

export class ApiError extends Error {
  constructor(
    public readonly code: string,
    message: string,
    public readonly status: number,
    public readonly requestId: string,
    public readonly details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export interface ClientOptions {
  getToken: () => string | null;
  onUnauthenticated?: () => void;
  fetchImpl?: typeof fetch;
  baseUrl?: string;
}

function randomHex(bytes: number): string {
  const a = new Uint8Array(bytes);
  crypto.getRandomValues(a);
  return Array.from(a, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** 12-80 letters, digits or hyphens: the API's idempotency-key format. One key per user action, reused on retry. */
export const newIdempotencyKey = (): string => `ui-${randomHex(16)}`;

const fill = (path: string, id: string): string => path.replace("{referral_id}", encodeURIComponent(id));
const fillWith = (path: string, name: string, value: string): string => path.replace(`{${name}}`, encodeURIComponent(value));

export function createClient(opts: ClientOptions) {
  const doFetch = opts.fetchImpl ?? ((...a: Parameters<typeof fetch>) => fetch(...a));
  const base = opts.baseUrl ?? "";

  async function request<T>(method: string, path: string, body?: unknown, extra: Record<string, string> = {}): Promise<T> {
    const token = opts.getToken();
    const headers: Record<string, string> = {
      accept: "application/json",
      "x-correlation-id": `ui-${randomHex(8)}`,
      ...extra,
    };
    if (token) headers.authorization = `Bearer ${token}`;
    if (body !== undefined) headers["content-type"] = "application/json";
    let res: Response;
    try {
      res = await doFetch(base + path, {
        method: method.toUpperCase(),
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        cache: "no-store",
        credentials: "omit",
        referrerPolicy: "no-referrer",
      });
    } catch {
      throw new ApiError("network_unavailable", "network unavailable", 0, "");
    }
    const text = await res.text();
    let json: unknown = null;
    try {
      json = text ? JSON.parse(text) : null;
    } catch {
      json = null;
    }
    if (!res.ok) {
      const env = (json as { error?: { code?: string; message?: string; requestId?: string; details?: Record<string, unknown> } } | null)?.error;
      const err = new ApiError(env?.code ?? "unknown_error", env?.message ?? res.statusText, res.status, env?.requestId ?? "", env?.details ?? {});
      // A refused offline lease is also a 401, but the person is still signed in. Ending the session would discard their unsent notes.
      if (res.status === 401 && err.code !== "lease_expired") opts.onUnauthenticated?.();
      throw err;
    }
    return json as T;
  }

  return {
    /** One page of the queue. Pass the previous page's `next_cursor` to get the next one. */
    workspace: (cursor?: string) =>
      request<Workspace>("get", cursor ? `${ENDPOINTS.workspace.path}?cursor=${encodeURIComponent(cursor)}` : ENDPOINTS.workspace.path),
    referral: (id: string) => request<ReferralDetail>("get", fill(ENDPOINTS.referral.path, id)),
    /** Records one verification. The service refuses an unknown kind and a closed referral. */
    addVerification: (id: string, body: VerificationIn) => request<ReferralDetail>("post", fill(ENDPOINTS.verification.path, id), body),
    /** A scheduling hold, not a legal hold. The service refuses a state that cannot be held. */
    placeReferralHold: (id: string, body: HoldIn) => request<ReferralDetail>("post", fill(ENDPOINTS.referralHold.path, id), body),
    /** Lifts a scheduling hold. The service returns the referral to validation pending, not to ready. */
    resumeReferral: (id: string, body: ResumeIn) => request<ReferralDetail>("post", fill(ENDPOINTS.referralResume.path, id), body),
    /** Asks for clinical review. The service accepts this only from validation pending or ready. */
    flagClinicalReview: (id: string, body: FlagReviewIn) => request<ReferralDetail>("post", fill(ENDPOINTS.clinicalReview.path, id), body),
    /** One page of referrals. Omit `state` for every state. The list never includes a score. */
    referrals: (state?: string, cursor?: string) => {
      const q = new URLSearchParams();
      if (state) q.set("state", state);
      if (cursor) q.set("cursor", cursor);
      const qs = q.toString();
      return request<ReferralList>("get", qs ? `${ENDPOINTS.referrals.path}?${qs}` : ENDPOINTS.referrals.path);
    },
    /** Sample size per arm. This does not create an experiment and it does not start one. */
    powerCalculation: (body: PowerIn) => request<PowerResult>("post", ENDPOINTS.power.path, body),
    /** One experiment. This does not start it, stop it, or assign anyone. */
    experiment: (id: string) => request<ExperimentView>("get", fillWith(ENDPOINTS.experiment.path, "experiment_id", id)),
    /** Assignment and delivery counts only. Outcomes are not in this report. */
    experimentReport: (id: string) => request<ExperimentReport>("get", fillWith(ENDPOINTS.experimentReport.path, "experiment_id", id)),
    /** The authorization rules. This does not change anyone's access. */
    accessMatrix: () => request<AccessMatrix>("get", ENDPOINTS.accessMatrix.path),
    /** One page of the audit chain, oldest first. Details are not in the response. */
    audit: (cursor?: string) => {
      const q = new URLSearchParams();
      if (cursor) q.set("cursor", cursor);
      const qs = q.toString();
      return request<AuditPage>("get", qs ? `${ENDPOINTS.audit.path}?${qs}` : ENDPOINTS.audit.path);
    },
    /** Records a clinical reviewer's disposition. The service decides whether the referral changes state. */
    recordClinicalClearance: (id: string, body: ClinicalClearIn) => request<ReferralDetail>("post", fill(ENDPOINTS.clinicalClearance.path, id), body),
    /** Documented closure. The service refuses a state that cannot close, and an active or unresolved appointment. */
    closeReferral: (id: string, body: CloseIn) => request<ReferralDetail>("post", fill(ENDPOINTS.referralClose.path, id), body),
    /** Records completed care on a scheduled referral. Not a closure for a decline or a withdrawn order. */
    recordCompletion: (id: string, body: CompletionIn) => request<ReferralDetail>("post", fill(ENDPOINTS.referralCompletion.path, id), body),
    slots: (id: string) => request<Slots>("get", fill(ENDPOINTS.slots.path, id)),
    /** Appointments stored for this referral. A pending reservation is not a confirmed visit. */
    referralAppointments: (id: string) => request<AppointmentList>("get", fill(ENDPOINTS.referralAppointments.path, id)),
    /** State changes for this referral, oldest first. The written reason and the evidence are not in the response. */
    referralHistory: (id: string) => request<StateHistory>("get", fill(ENDPOINTS.referralHistory.path, id)),
    /** Issues proposals for this referral. A proposal is not a reservation and not a confirmed visit. This does not book. */
    issueProposals: (referralId: string) => request<Proposals>("post", ENDPOINTS.proposals.path, { referral_id: referralId }),
    book: (body: BookRequest, idempotencyKey: string) =>
      request<BookResult>("post", ENDPOINTS.book.path, body, { "idempotency-key": idempotencyKey }),
    /** The outbox job created for a booking. `done` means the job finished, not that the visit is confirmed. */
    job: (id: string) => request<OutboxJob>("get", fillWith(ENDPOINTS.job.path, "job_id", id)),
    /** The degraded-mode catalog, plus the scoring state this server reports now. */
    degradedModes: () => request<DegradedModes>("get", ENDPOINTS.degradedModes.path),
    /** The eighteen human gates. Every status is open. This does not sign a gate. */
    humanGates: () => request<HumanGates>("get", ENDPOINTS.humanGates.path),
    /** The ten roadmap rows that had no implementation. Every status is open. This does not close one. */
    openWork: () => request<OpenWork>("get", ENDPOINTS.openWork.path),
    /** The eight decisions to start. Every status is open. This does not perform one. */
    decisionPackets: () => request<DecisionPackets>("get", ENDPOINTS.decisionPackets.path),
    /** The fencing epoch this server reports. The page does not advance it. */
    recoveryEpoch: () => request<RecoveryEpochView>("get", ENDPOINTS.recoveryEpoch.path),
    /** The generated evaluation file. Missing means it has not been generated. This does not approve a model. */
    evaluation: () => request<EvaluationReport>("get", ENDPOINTS.evaluation.path),
    /** Drift between two windows. A breach does not change serving. This does not approve a model. */
    modelMonitoring: () => request<ModelMonitoring>("get", ENDPOINTS.modelMonitoring.path),
    /** The appointment as stored. The page compares `referral_id` before offering a cancel. */
    appointment: (id: string) => request<AppointmentView>("get", fillWith(ENDPOINTS.appointment.path, "appointment_id", id)),
    /** Cancellation is idempotent. Capacity is released only after source reconciliation, which the reply states. */
    cancelAppointment: (id: string, body: CancelIn, idempotencyKey: string) =>
      request<CancelResult>("post", fillWith(ENDPOINTS.appointmentCancel.path, "appointment_id", id), body, { "idempotency-key": idempotencyKey }),
    /** Replaces a confirmed visit with a pending reservation. Does not close the referral. */
    rescheduleAppointment: (id: string, body: RescheduleIn, idempotencyKey: string) =>
      request<RescheduleResult>("post", fillWith(ENDPOINTS.appointmentReschedule.path, "appointment_id", id), body, { "idempotency-key": idempotencyKey }),
    /** The reconciliation owner closes an unresolved exception. The reply says whether the referral is ready again. */
    resolveAppointment: (id: string, body: ResolveIn) =>
      request<ResolveResult>("post", fillWith(ENDPOINTS.appointmentResolve.path, "appointment_id", id), body),
    /** No row is open. Reading it does not record an outcome. */
    appointmentOutcome: (id: string) =>
      request<OutcomeView>("get", fillWith(ENDPOINTS.appointmentOutcome.path, "appointment_id", id)),
    /** Records one reconciled outcome. A score cannot. Unknown stays open until this. */
    recordOutcome: (id: string, body: OutcomeIn) =>
      request<OutcomeView>("post", fillWith(ENDPOINTS.appointmentOutcomeRecord.path, "appointment_id", id), body),
    /** Records authenticated documentation. Does not close the referral. The service accepts this only from documentation pending. */
    completeVisit: (id: string, body: CompleteVisitIn) =>
      request<AppointmentView>("post", fillWith(ENDPOINTS.visitComplete.path, "appointment_id", id), body),
    /** Records that the patient was not present. Does not close the referral and does not record completed care. */
    markNoShow: (id: string, body: NoShowIn) =>
      request<AppointmentView>("post", fillWith(ENDPOINTS.visitNoShow.path, "appointment_id", id), body),
    /** Records that the visit happened and the service was not completed. Not a no-show. A scheduled referral with no other visit is ready again. */
    markServiceIncomplete: (id: string, body: IncompleteServiceIn) =>
      request<AppointmentView>("post", fillWith(ENDPOINTS.visitIncomplete.path, "appointment_id", id), body),
    /** The notes the clinician recorded on their device for this visit. Not the authenticated documentation. */
    visitNotes: (id: string) => request<VisitNotes>("get", fillWith(ENDPOINTS.visitNotes.path, "appointment_id", id)),
    supportScore: (id: string) => request<SupportScore>("get", fill(ENDPOINTS.supportScore.path, id)),
    downtime: () => request<Downtime>("get", ENDPOINTS.downtime.path),
    accessReport: (sinceDays = 90) =>
      request<AccessReport>(
        "get",
        sinceDays === 90 ? ENDPOINTS.accessReport.path : `${ENDPOINTS.accessReport.path}?since_days=${sinceDays}`,
      ),
    /** First of two signatures: it counts as a sign-off only once someone in the other access role countersigns. */
    attest: (reportDigest: string, comment: string) =>
      request<Attestation>("post", ENDPOINTS.attest.path, { report_digest: reportDigest, comment }),
    /** Second signature, of the digest of the report this person read. Sends the statement that they are a different person. */
    countersign: (attestationId: string, reportDigest: string, comment: string) =>
      request<Attestation>("post", fillWith(ENDPOINTS.countersign.path, "attestation_id", attestationId), {
        report_digest: reportDigest,
        comment,
        confirm_distinct_person: true,
      }),
    withdrawAttestation: (attestationId: string) =>
      request<Attestation>("post", fillWith(ENDPOINTS.withdrawAttestation.path, "attestation_id", attestationId)),
    suspend: (subject: string, reason: string) =>
      request<SubjectState>("post", fillWith(ENDPOINTS.suspend.path, "subject", subject), { reason }),
    /** A suspension already holds; someone in the other access role confirms it. Sends the statement that they are a different person. */
    confirmSuspension: (subject: string) =>
      request<SubjectState>("post", fillWith(ENDPOINTS.confirmSuspension.path, "subject", subject), { confirm_distinct_person: true }),
    /** First of two steps: asks to let a suspended person back in. A different administrator must approve. */
    restore: (subject: string) => request<SubjectState>("post", fillWith(ENDPOINTS.restore.path, "subject", subject)),
    approveRestore: (subject: string) => request<SubjectState>("post", fillWith(ENDPOINTS.approveRestore.path, "subject", subject)),
    cancelRestore: (subject: string) => request<SubjectState>("post", fillWith(ENDPOINTS.cancelRestore.path, "subject", subject)),
    takeBreakGlass: (body: BreakGlassRequest) => request<BreakGlassGrant>("post", ENDPOINTS.breakGlass.path, body),
    endBreakGlass: (grantId: string) => request<BreakGlassGrant>("post", fillWith(ENDPOINTS.endBreakGlass.path, "grant_id", grantId)),
    reviewBreakGlass: (grantId: string, body: ReviewRequest) =>
      request<BreakGlassGrant>("post", fillWith(ENDPOINTS.reviewBreakGlass.path, "grant_id", grantId), body),
    /** Active holds by default. Pass `activeOnly` false to include released ones, which are never deleted. */
    legalHolds: (cursor?: string, activeOnly = true) => {
      const q = new URLSearchParams();
      if (!activeOnly) q.set("active_only", "false");
      if (cursor) q.set("cursor", cursor);
      const qs = q.toString();
      return request<LegalHoldPage>("get", qs ? `${ENDPOINTS.legalHolds.path}?${qs}` : ENDPOINTS.legalHolds.path);
    },
    placeLegalHold: (body: LegalHoldIn) => request<LegalHold>("post", ENDPOINTS.legalHoldPlace.path, body),
    releaseLegalHold: (id: string, body: LegalHoldReleaseIn) =>
      request<LegalHold>("post", fillWith(ENDPOINTS.legalHoldRelease.path, "hold_id", id), body),
    /** One page of pending identity reviews, oldest first. Pass the previous page's `next_cursor` for the next one. */
    identityReviews: (cursor?: string) =>
      request<IdentityReviewPage>("get", cursor ? `${ENDPOINTS.identityReviews.path}?cursor=${encodeURIComponent(cursor)}` : ENDPOINTS.identityReviews.path),
    /** Link (same person) or distinct (different people). The service refuses a guess and an identifier conflict marked distinct. */
    decideIdentityReview: (id: string, body: IdentityDecision) =>
      request<{ id: string; status: string }>("post", fillWith(ENDPOINTS.identityDecision.path, "review_id", id), body),
    /** One snapshot of the daily counts. There is no next page. */
    reconciliationReport: () => request<ReconciliationReport>("get", ENDPOINTS.reconciliationReport.path),
    /** One page of one patient's disclosure log, oldest first. Pass the previous page's `next_cursor` until it is null. */
    disclosures: (patientRef: string, cursor?: string) => {
      const path = fillWith(ENDPOINTS.disclosures.path, "patient_ref", patientRef);
      return request<DisclosurePage>("get", cursor ? `${path}?cursor=${encodeURIComponent(cursor)}` : path);
    },
    safetyAlerts: () => request<SafetyAlerts>("get", ENDPOINTS.safetyAlerts.path),
    acknowledgeAlert: (id: string) => request<SafetyAlert>("post", fillWith(ENDPOINTS.safetyAcknowledge.path, "alert_id", id)),
    closeAlert: (id: string, body: SafetyClose) => request<SafetyAlert>("post", fillWith(ENDPOINTS.safetyClose.path, "alert_id", id), body),
    offlineLease: (deviceId: string, shiftEnd: string) =>
      request<LeaseGrant>("post", ENDPOINTS.offlineLease.path, { device_id: deviceId, shift_end: shiftEnd }),
    offlineSchedule: () => request<Schedule>("get", ENDPOINTS.offlineSchedule.path),
    offlineSync: (leaseToken: string, deviceId: string, events: QueuedEvent[]) =>
      request<SyncResponse>("post", ENDPOINTS.offlineSync.path, { lease_token: leaseToken, device_id: deviceId, events }),
  };
}

export type Client = ReturnType<typeof createClient>;
