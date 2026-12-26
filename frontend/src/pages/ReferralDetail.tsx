import { useRef, useState, type FormEvent } from "react";
import { ApiError, newIdempotencyKey } from "../api/client";
import type { AppointmentView, BookResult, CancelIn, ClinicalClearIn, CloseIn, CompletionIn, FlagReviewIn, HoldIn, IncompleteServiceIn, NoShowIn, Proposals, RescheduleIn, ResumeIn, Slot, VerificationRecord } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime, list } from "../components/format";
import { SupportScorePanel } from "../components/SupportScorePanel";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

export function ReferralDetail({ id }: { id: string }) {
  const { client } = useSession();
  const online = useOnline();
  const [ref, reloadRef] = useLoad(() => client.referral(id), `referral:${id}`);
  const [slots, reloadSlots] = useLoad(() => client.slots(id), `slots:${id}`);
  const [booked, setBooked] = useState<BookResult | null>(null);
  const [jobSeed, setJobSeed] = useState<string | null>(null);
  const [bookError, setBookError] = useState<string | null>(null);
  const keys = useRef(new Map<string, string>()); // one idempotency key per slot so a retry replays rather than double-books

  const book = async (slot: Slot) => {
    if (ref.status !== "ok") return;
    const k = `${slot.clinician_id}|${slot.start}|${ref.data.version}`;
    const key = keys.current.get(k) ?? newIdempotencyKey();
    keys.current.set(k, key);
    setBookError(null);
    try {
      const result = await client.book(
        { referral_id: id, clinician_id: slot.clinician_id, start: slot.start, expected_referral_version: ref.data.version, rationale: t("detail.book.rationale") },
        key,
      );
      setBooked(result);
      if (result.job?.id) setJobSeed(result.job.id);
      reloadRef();
      reloadSlots();
    } catch (e) {
      const err = e instanceof ApiError ? e : new ApiError("unknown_error", String(e), 0, "");
      setBookError(t("detail.book.failed", { message: err.message }));
    }
  };

  return (
    <section aria-labelledby="detail-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="detail-h">{t("detail.title", { id })}</h1>
      {ref.status === "loading" && <Loading />}
      {ref.status === "error" && <ErrorNotice error={ref.error} onRetry={reloadRef} />}
      {ref.status === "ok" && (
        <>
          <dl>
            <dt>{t("detail.state")}</dt>
            <dd>{ref.data.state}</dd>
            <dt>{t("detail.service")}</dt>
            <dd>{ref.data.service}</dd>
            <dt>{t("detail.region")}</dt>
            <dd>{ref.data.region}</dd>
            <dt>{t("detail.language")}</dt>
            <dd>{ref.data.language}</dd>
            <dt>{t("detail.waiting")}</dt>
            <dd>{ref.data.waiting_days}</dd>
            <dt>{t("detail.next")}</dt>
            <dd>{ref.data.next_action}</dd>
            {ref.data.hold_reason && (
              <>
                <dt>{t("detail.hold")}</dt>
                <dd>{ref.data.hold_reason}</dd>
              </>
            )}
          </dl>
          <h2>{t("detail.readiness")}</h2>
          <p>{ref.data.readiness.ready ? t("detail.ready") : t("detail.notReady")}</p>
          {ref.data.readiness.missing.length > 0 && <p>{t("detail.missing", { items: list(ref.data.readiness.missing) })}</p>}
          {ref.data.readiness.expired.length > 0 && <p>{t("detail.expired", { items: list(ref.data.readiness.expired) })}</p>}
        </>
      )}
      <Verifications id={id} items={ref.status === "ok" ? (ref.data.verifications ?? NO_VERIFICATIONS) : null} online={online} onRecorded={reloadRef} />
      <SchedulingHold id={id} version={ref.status === "ok" ? ref.data.version : null} online={online} onRecorded={reloadRef} />
      <ResumeHold id={id} version={ref.status === "ok" ? ref.data.version : null} online={online} onRecorded={reloadRef} />
      <FlagReview id={id} version={ref.status === "ok" ? ref.data.version : null} online={online} onRecorded={reloadRef} />
      <ClinicalClearance id={id} version={ref.status === "ok" ? ref.data.version : null} online={online} onRecorded={reloadRef} />
      <CloseReferral id={id} version={ref.status === "ok" ? ref.data.version : null} online={online} onRecorded={reloadRef} />
      <CancelAppointment id={id} online={online} onRecorded={reloadRef} />
      <RescheduleVisit id={id} version={ref.status === "ok" ? ref.data.version : null} online={online} onRecorded={reloadRef} />
      <NoShow id={id} online={online} onRecorded={reloadRef} />
      <IncompleteService id={id} online={online} onRecorded={reloadRef} />
      <RecordCompletion id={id} version={ref.status === "ok" ? ref.data.version : null} online={online} onRecorded={reloadRef} />
      <IssueProposals id={id} online={online} />
      <ReferralAppointments id={id} online={online} />
      <ReferralHistory id={id} online={online} />

      <h2>{t("detail.slots")}</h2>
      <p>{t("detail.slots.note")}</p>
      {!online && <p role="status">{t("detail.book.offline")}</p>}
      {booked && (
        <p role="status">
          {booked.appointment.display_state}. {t("detail.book.pending")}
        </p>
      )}
      {bookError && <p role="alert">{bookError}</p>}
      <BookingJob seedId={jobSeed} online={online} />
      {slots.status === "loading" && <Loading />}
      {slots.status === "error" && <ErrorNotice error={slots.error} onRetry={reloadSlots} />}
      {slots.status === "ok" &&
        (slots.data.slots.length === 0 ? (
          <p>{t("detail.slots.none", { reasons: list([...slots.data.blocked_reasons, ...slots.data.explanation]) })}</p>
        ) : (
          <table>
            <caption>{t("detail.slots")}</caption>
            <thead>
              <tr>
                <th scope="col">{t("detail.slots.col.time")}</th>
                <th scope="col">{t("detail.slots.col.clinician")}</th>
                <th scope="col">{t("detail.slots.col.action")}</th>
              </tr>
            </thead>
            <tbody>
              {slots.data.slots.map((s) => (
                <tr key={`${s.clinician_id}-${s.start}`}>
                  <td>{formatDateTime(s.start)}</td>
                  <td>{s.clinician_id}</td>
                  <td>
                    <button type="button" disabled={!online || ref.status !== "ok"} onClick={() => void book(s)}>
                      {t("detail.book", { time: formatDateTime(s.start), clinician: s.clinician_id })}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}

      <SupportScorePanel referralId={id} online={online} />
    </section>
  );
}

function jobStatusText(status: string): string {
  if (status === "pending") return t("job.status.pending");
  if (status === "processing") return t("job.status.processing");
  if (status === "done") return t("job.status.done");
  if (status === "dead") return t("job.status.dead");
  return t("job.status.other", { status });
}

function JobPanel({ id }: { id: string }) {
  const { client } = useSession();
  const [job, reload] = useLoad(() => client.job(id), `job:${id}`);
  return (
    <>
      {job.status === "loading" && <Loading />}
      {job.status === "error" && <ErrorNotice error={job.error} onRetry={reload} />}
      {job.status === "ok" && (
        <>
          <dl>
            <dt>{t("job.status")}</dt>
            <dd>{jobStatusText(job.data.status)}</dd>
            <dt>{t("job.attempts")}</dt>
            <dd>{job.data.attempts}</dd>
            <dt>{t("job.created")}</dt>
            <dd>{formatDateTime(job.data.created_at)}</dd>
          </dl>
          <p>
            <button type="button" onClick={reload}>
              {t("job.refresh")}
            </button>
          </p>
        </>
      )}
    </>
  );
}

function VisitNotes({ id }: { id: string }) {
  const { client } = useSession();
  const [notes, reload] = useLoad(() => client.visitNotes(id), `notes:${id}`);

  return (
    <>
      <h3>{t("detail.notes", { id })}</h3>
      <p>{t("detail.notes.help")}</p>
      {notes.status === "loading" && <Loading />}
      {notes.status === "error" && <ErrorNotice error={notes.error} onRetry={reload} />}
      {notes.status === "ok" && notes.data.items.length === 0 && <p>{t("detail.notes.none")}</p>}
      {notes.status === "ok" && notes.data.items.length > 0 && (
        <ul>
          {notes.data.items.map((n) => (
            <li key={`${n.occurred_at}:${n.by}:${n.text}`}>{t("detail.notes.item", { at: formatDateTime(n.occurred_at), by: n.by, text: n.text })}</li>
          ))}
        </ul>
      )}
    </>
  );
}

function ReferralAppointments({ id, online }: { id: string; online: boolean }) {
  const { client } = useSession();
  const [asked, setAsked] = useState(false);
  const [notesFor, setNotesFor] = useState<string | null>(null);
  const [page, reload] = useLoad(async () => (asked ? client.referralAppointments(id) : null), asked ? `appts:${id}` : "");

  return (
    <>
      <h2>{t("detail.appts")}</h2>
      <p>{t("detail.appts.help")}</p>
      {!online && <p role="status">{t("detail.appts.offline")}</p>}
      <p>
        <button type="button" disabled={!online} onClick={() => (asked ? reload() : setAsked(true))}>
          {t("detail.appts.show")}
        </button>
      </p>
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {page.status === "ok" && page.data && page.data.items.length === 0 && <p>{t("detail.appts.none")}</p>}
      {page.status === "ok" && page.data && page.data.items.length > 0 && (
        <table>
          <caption>{t("detail.appts")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("detail.appts.col.id")}</th>
              <th scope="col">{t("detail.appts.col.time")}</th>
              <th scope="col">{t("detail.appts.col.clinician")}</th>
              <th scope="col">{t("detail.appts.col.state")}</th>
              <th scope="col">{t("detail.appts.col.notes")}</th>
            </tr>
          </thead>
          <tbody>
            {page.data.items.map((a) => (
              <tr key={a.id}>
                <th scope="row">{a.id}</th>
                <td>{formatDateTime(a.start)}</td>
                <td>{a.clinician_id}</td>
                <td>{a.display_state}</td>
                <td>
                  <button type="button" disabled={!online} onClick={() => setNotesFor(a.id)}>
                    {t("detail.notes.show", { id: a.id })}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {notesFor && <VisitNotes key={notesFor} id={notesFor} />}
    </>
  );
}

function ReferralHistory({ id, online }: { id: string; online: boolean }) {
  const { client } = useSession();
  const [asked, setAsked] = useState(false);
  const [page, reload] = useLoad(async () => (asked ? client.referralHistory(id) : null), asked ? `history:${id}` : "");

  return (
    <>
      <h2>{t("detail.history")}</h2>
      <p>{t("detail.history.help")}</p>
      {!online && <p role="status">{t("detail.history.offline")}</p>}
      <p>
        <button type="button" disabled={!online} onClick={() => (asked ? reload() : setAsked(true))}>
          {t("detail.history.show")}
        </button>
      </p>
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {page.status === "ok" && page.data && page.data.items.length === 0 && <p>{t("detail.history.none")}</p>}
      {page.status === "ok" && page.data && page.data.items.length > 0 && (
        <table>
          <caption>{t("detail.history")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("detail.history.col.seq")}</th>
              <th scope="col">{t("detail.history.col.when")}</th>
              <th scope="col">{t("detail.history.col.from")}</th>
              <th scope="col">{t("detail.history.col.to")}</th>
              <th scope="col">{t("detail.history.col.command")}</th>
              <th scope="col">{t("detail.history.col.actor")}</th>
            </tr>
          </thead>
          <tbody>
            {page.data.items.map((e) => (
              <tr key={e.seq}>
                <th scope="row">{e.seq}</th>
                <td>{formatDateTime(e.at)}</td>
                <td>{e.from_state ?? t("detail.history.fromEmpty")}</td>
                <td>{e.to_state}</td>
                <td>{e.command}</td>
                <td>{e.actor}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}

function IssueProposals({ id, online }: { id: string; online: boolean }) {
  const { client } = useSession();
  const [result, setResult] = useState<Proposals | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy) return;
    setBusy(true);
    setFailure(null);
    try {
      setResult(await client.issueProposals(id));
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("propose.failed", { message: api.message }));
      setResult(null);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("propose.title")}</h2>
      <p>{t("propose.help")}</p>
      {!online && <p role="status">{t("propose.offline")}</p>}
      {failure && <p role="alert">{failure}</p>}
      <form onSubmit={(e) => void submit(e)}>
        <button type="submit" disabled={!online || busy}>
          {t("propose.submit")}
        </button>
      </form>
      {result && result.slots.length === 0 && <p>{t("propose.none", { reasons: list([...result.blocked_reasons, ...result.explanation]) })}</p>}
      {result && result.slots.length > 0 && (
        <>
          <p>{t("propose.issued")}</p>
          <table>
            <caption>{t("propose.title")}</caption>
            <thead>
              <tr>
                <th scope="col">{t("propose.col.id")}</th>
                <th scope="col">{t("propose.col.time")}</th>
                <th scope="col">{t("propose.col.clinician")}</th>
              </tr>
            </thead>
            <tbody>
              {result.slots.map((s) => (
                <tr key={s.proposal_id}>
                  <th scope="row">{s.proposal_id}</th>
                  <td>{formatDateTime(s.start)}</td>
                  <td>{s.clinician_id}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}

function BookingJob({ seedId, online }: { seedId: string | null; online: boolean }) {
  const [jobId, setJobId] = useState("");
  const [active, setActive] = useState<string | null>(null);
  const [generation, setGeneration] = useState(0);
  const [seenSeed, setSeenSeed] = useState<string | null>(null);
  if (seedId && seedId !== seenSeed) {
    setSeenSeed(seedId);
    setJobId(seedId);
    setActive(seedId);
    setGeneration((n) => n + 1);
  }

  const lookup = (e: FormEvent) => {
    e.preventDefault();
    const id = jobId.trim();
    if (!online || id === "") return;
    setActive(id);
    setGeneration((n) => n + 1);
  };

  return (
    <>
      <h2>{t("job.title")}</h2>
      <p>{t("job.help")}</p>
      {!online && <p role="status">{t("job.offline")}</p>}
      <form onSubmit={lookup}>
        <fieldset>
          <legend>{t("job.legend")}</legend>
          <p>
            <label>
              {t("job.id")} <input value={jobId} onChange={(e) => setJobId(e.target.value)} size={40} autoComplete="off" />
            </label>
          </p>
          <button type="submit" disabled={!online || jobId.trim() === ""}>
            {t("job.submit")}
          </button>
        </fieldset>
      </form>
      {active && online && <JobPanel key={`${active}:${generation}`} id={active} />}
    </>
  );
}

const VERIFICATION_KINDS = ["order", "eligibility", "agreement", "supporting_data", "authorization"] as const;
const NO_VERIFICATIONS: VerificationRecord[] = [];

function kindText(kind: string): string {
  if (kind === "order") return t("verify.kind.order");
  if (kind === "eligibility") return t("verify.kind.eligibility");
  if (kind === "agreement") return t("verify.kind.agreement");
  if (kind === "supporting_data") return t("verify.kind.supporting_data");
  if (kind === "authorization") return t("verify.kind.authorization");
  return t("verify.kind.other", { kind });
}

/** The value of a datetime-local control is this device's local time. Send it with a timezone so the API can store an instant. */
function deviceIso(local: string): string | null {
  if (!local) return null;
  const parsed = new Date(local);
  return Number.isNaN(parsed.getTime()) ? null : parsed.toISOString();
}

function Verifications({ id, items, online, onRecorded }: { id: string; items: VerificationRecord[] | null; online: boolean; onRecorded: () => void }) {
  const { client } = useSession();
  const [shown, setShown] = useState<VerificationRecord[]>([]);
  const [kind, setKind] = useState("");
  const [effectiveFrom, setEffectiveFrom] = useState("");
  const [expiresAt, setExpiresAt] = useState("");
  const [sourceRef, setSourceRef] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (items && items !== shown) setShown(items);

  const from = deviceIso(effectiveFrom);
  const expires = expiresAt === "" ? null : deviceIso(expiresAt);
  const ready = kind !== "" && from !== null && sourceRef.trim() !== "" && rationale.trim() !== "" && (expiresAt === "" || expires !== null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || from === null) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    try {
      await client.addVerification(id, {
        kind,
        effective_from: from,
        ...(expires ? { expires_at: expires } : {}),
        source_ref: sourceRef.trim(),
        rationale: rationale.trim(),
      });
      setNotice(t("verify.recorded", { kind: kindText(kind) }));
      setKind("");
      setEffectiveFrom("");
      setExpiresAt("");
      setSourceRef("");
      setRationale("");
      onRecorded();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("verify.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("verify.title")}</h2>
      <p>{t("verify.help")}</p>
      {!online && <p role="status">{t("verify.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      {shown.length === 0 ? (
        <p>{t("verify.none")}</p>
      ) : (
        <table>
          <caption>{t("verify.caption")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("verify.col.kind")}</th>
              <th scope="col">{t("verify.col.from")}</th>
              <th scope="col">{t("verify.col.expires")}</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((v, i) => (
              <tr key={`${v.kind}|${v.effective_from}|${i}`}>
                <th scope="row">{kindText(v.kind)}</th>
                <td>{formatDateTime(v.effective_from)}</td>
                <td>{v.expires_at ? formatDateTime(v.expires_at) : t("verify.noExpiry")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("verify.legend")}</legend>
          <p>
            <label>
              {t("verify.kind")}{" "}
              <select value={kind} onChange={(e) => setKind(e.target.value)}>
                <option value="">{t("verify.kind.choose")}</option>
                {VERIFICATION_KINDS.map((k) => (
                  <option key={k} value={k}>
                    {kindText(k)}
                  </option>
                ))}
              </select>
            </label>
          </p>
          <p>
            <label>
              {t("verify.from")} <input type="datetime-local" value={effectiveFrom} onChange={(e) => setEffectiveFrom(e.target.value)} />
            </label>
          </p>
          <p>
            <label>
              {t("verify.expires")} <input type="datetime-local" value={expiresAt} onChange={(e) => setExpiresAt(e.target.value)} />
            </label>
          </p>
          <p>
            <label>
              {t("verify.source")}{" "}
              <input value={sourceRef} onChange={(e) => setSourceRef(e.target.value)} maxLength={128} size={40} autoComplete="off" />
            </label>
          </p>
          <p>
            <label>
              {t("verify.rationale")}{" "}
              <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("verify.submit")}
          </button>
        </fieldset>
      </form>
    </>
  );
}

function SchedulingHold({ id, version, online, onRecorded }: { id: string; version: number | null; online: boolean; onRecorded: () => void }) {
  const { client } = useSession();
  const [reason, setReason] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = version !== null && reason.trim() !== "" && rationale.trim() !== "";

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || version === null) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    const body: HoldIn = { hold_reason: reason.trim(), rationale: rationale.trim(), expected_version: version };
    try {
      await client.placeReferralHold(id, body);
      setNotice(t("hold.recorded"));
      setReason("");
      setRationale("");
      onRecorded();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("hold.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("hold.title")}</h2>
      <p>{t("hold.help")}</p>
      {!online && <p role="status">{t("hold.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("hold.legend")}</legend>
          <p>
            <label>
              {t("hold.reason")} <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={200} size={50} />
            </label>
          </p>
          <p>
            <label>
              {t("hold.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("hold.submit")}
          </button>
        </fieldset>
      </form>
    </>
  );
}

function ResumeHold({ id, version, online, onRecorded }: { id: string; version: number | null; online: boolean; onRecorded: () => void }) {
  const { client } = useSession();
  const [reason, setReason] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = version !== null && reason.trim() !== "" && rationale.trim() !== "";

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || version === null) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    const body: ResumeIn = { resume_reason: reason.trim(), rationale: rationale.trim(), expected_version: version };
    try {
      await client.resumeReferral(id, body);
      setNotice(t("resume.recorded"));
      setReason("");
      setRationale("");
      onRecorded();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("resume.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("resume.title")}</h2>
      <p>{t("resume.help")}</p>
      {!online && <p role="status">{t("resume.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("resume.legend")}</legend>
          <p>
            <label>
              {t("resume.reason")} <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={200} size={50} />
            </label>
          </p>
          <p>
            <label>
              {t("resume.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("resume.submit")}
          </button>
        </fieldset>
      </form>
    </>
  );
}

function RecordCompletion({ id, version, online, onRecorded }: { id: string; version: number | null; online: boolean; onRecorded: () => void }) {
  const { client } = useSession();
  const [encounter, setEncounter] = useState("");
  const [evidence, setEvidence] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = version !== null && encounter.trim() !== "" && evidence.trim() !== "" && rationale.trim() !== "";

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || version === null) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    const body: CompletionIn = {
      encounter_reference: encounter.trim(),
      authenticated_evidence: evidence.trim(),
      rationale: rationale.trim(),
      expected_version: version,
    };
    try {
      await client.recordCompletion(id, body);
      setNotice(t("care.recorded"));
      setEncounter("");
      setEvidence("");
      setRationale("");
      onRecorded();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("care.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("care.title")}</h2>
      <p>{t("care.help")}</p>
      {!online && <p role="status">{t("care.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("care.title")}</legend>
          <p>
            <label>
              {t("care.encounter")} <input value={encounter} onChange={(e) => setEncounter(e.target.value)} maxLength={128} size={40} />
            </label>
          </p>
          <p>
            <label>
              {t("care.evidence")} <input value={evidence} onChange={(e) => setEvidence(e.target.value)} maxLength={128} size={40} />
            </label>
          </p>
          <p>
            <label>
              {t("care.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("care.submit")}
          </button>
        </fieldset>
      </form>
    </>
  );
}

function FlagReview({ id, version, online, onRecorded }: { id: string; version: number | null; online: boolean; onRecorded: () => void }) {
  const { client } = useSession();
  const [trigger, setTrigger] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = version !== null && trigger.trim() !== "" && rationale.trim() !== "";

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || version === null) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    const body: FlagReviewIn = { trigger: trigger.trim(), rationale: rationale.trim(), expected_version: version };
    try {
      await client.flagClinicalReview(id, body);
      setNotice(t("flag.recorded"));
      setTrigger("");
      setRationale("");
      onRecorded();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("flag.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("flag.title")}</h2>
      <p>{t("flag.help")}</p>
      {!online && <p role="status">{t("flag.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("flag.legend")}</legend>
          <p>
            <label>
              {t("flag.trigger")} <input value={trigger} onChange={(e) => setTrigger(e.target.value)} maxLength={200} size={50} />
            </label>
          </p>
          <p>
            <label>
              {t("flag.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("flag.submit")}
          </button>
        </fieldset>
      </form>
    </>
  );
}

const DISPOSITIONS = ["cleared", "hold_continued", "return_to_source", "close_referral"] as const;

function dispositionText(disposition: string): string {
  if (disposition === "cleared") return t("clear.disposition.cleared");
  if (disposition === "hold_continued") return t("clear.disposition.hold_continued");
  if (disposition === "return_to_source") return t("clear.disposition.return_to_source");
  if (disposition === "close_referral") return t("clear.disposition.close_referral");
  return t("clear.disposition.other", { disposition });
}

function ClinicalClearance({ id, version, online, onRecorded }: { id: string; version: number | null; online: boolean; onRecorded: () => void }) {
  const { client } = useSession();
  const [disposition, setDisposition] = useState("");
  const [reviewerId, setReviewerId] = useState("");
  const [evidenceRef, setEvidenceRef] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = version !== null && disposition !== "" && reviewerId.trim() !== "" && evidenceRef.trim() !== "" && rationale.trim() !== "";

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || version === null) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    const body: ClinicalClearIn = {
      disposition,
      reviewer_id: reviewerId.trim(),
      evidence_ref: evidenceRef.trim(),
      rationale: rationale.trim(),
      expected_version: version,
    };
    try {
      await client.recordClinicalClearance(id, body);
      setNotice(t("clear.recorded", { disposition: dispositionText(disposition) }));
      setDisposition("");
      setReviewerId("");
      setEvidenceRef("");
      setRationale("");
      onRecorded();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("clear.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("clear.title")}</h2>
      <p>{t("clear.help")}</p>
      {!online && <p role="status">{t("clear.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("clear.legend")}</legend>
          <p>
            <label>
              {t("clear.disposition")}{" "}
              <select value={disposition} onChange={(e) => setDisposition(e.target.value)}>
                <option value="">{t("clear.disposition.choose")}</option>
                {DISPOSITIONS.map((d) => (
                  <option key={d} value={d}>
                    {dispositionText(d)}
                  </option>
                ))}
              </select>
            </label>
          </p>
          <p>
            <label>
              {t("clear.reviewer")} <input value={reviewerId} onChange={(e) => setReviewerId(e.target.value)} maxLength={64} size={40} autoComplete="off" />
            </label>
          </p>
          <p>
            <label>
              {t("clear.evidence")} <input value={evidenceRef} onChange={(e) => setEvidenceRef(e.target.value)} maxLength={128} size={40} autoComplete="off" />
            </label>
          </p>
          <p>
            <label>
              {t("clear.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("clear.submit")}
          </button>
        </fieldset>
      </form>
    </>
  );
}

function CloseReferral({ id, version, online, onRecorded }: { id: string; version: number | null; online: boolean; onRecorded: () => void }) {
  const { client } = useSession();
  const [reason, setReason] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = version !== null && reason.trim() !== "" && rationale.trim() !== "";

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || version === null) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    const body: CloseIn = { closure_reason: reason.trim(), rationale: rationale.trim(), expected_version: version };
    try {
      await client.closeReferral(id, body);
      setNotice(t("close.recorded"));
      setReason("");
      setRationale("");
      onRecorded();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("close.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("close.title")}</h2>
      <p>{t("close.help")}</p>
      {!online && <p role="status">{t("close.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("close.legend")}</legend>
          <p>
            <label>
              {t("close.reason")} <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={200} size={50} autoComplete="off" />
            </label>
          </p>
          <p>
            <label>
              {t("close.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("close.submit")}
          </button>
        </fieldset>
      </form>
    </>
  );
}

const CANCEL_CATEGORIES = ["patient", "operational", "provider"] as const;

function categoryText(category: string): string {
  if (category === "patient") return t("cancel.category.patient");
  if (category === "operational") return t("cancel.category.operational");
  if (category === "provider") return t("cancel.category.provider");
  return t("cancel.category.other", { category });
}

function NoShow({ id, online, onRecorded }: { id: string; online: boolean; onRecorded: () => void }) {
  const { client } = useSession();
  const [visitId, setVisitId] = useState("");
  const [loaded, setLoaded] = useState<AppointmentView | null>(null);
  const [otherReferral, setOtherReferral] = useState(false);
  const [attempt, setAttempt] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = loaded !== null && loaded.referral_id === id && attempt.trim() !== "" && rationale.trim() !== "";

  const lookup = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || visitId.trim() === "") return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    setOtherReferral(false);
    setLoaded(null);
    try {
      const appt = await client.appointment(visitId.trim());
      if (appt.referral_id !== id) setOtherReferral(true);
      else setLoaded(appt);
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("noshow.lookupFailed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || loaded === null) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    const body: NoShowIn = { attempt_log: attempt.trim(), rationale: rationale.trim(), expected_version: loaded.version };
    try {
      await client.markNoShow(loaded.id, body);
      setNotice(t("noshow.recorded"));
      setLoaded(null);
      setVisitId("");
      setAttempt("");
      setRationale("");
      onRecorded();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("noshow.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("noshow.title")}</h2>
      <p>{t("noshow.help")}</p>
      {!online && <p role="status">{t("noshow.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      {otherReferral && <p role="status">{t("noshow.otherReferral")}</p>}
      <form onSubmit={(e) => void lookup(e)}>
        <p>
          <label>
            {t("noshow.id")} <input value={visitId} onChange={(e) => setVisitId(e.target.value)} size={40} autoComplete="off" />
          </label>
        </p>
        <button type="submit" disabled={!online || busy || visitId.trim() === ""}>
          {t("noshow.lookup")}
        </button>
      </form>
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("noshow.title")}</legend>
          <p>
            <label>
              {t("noshow.attempt")} <input value={attempt} onChange={(e) => setAttempt(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <p>
            <label>
              {t("noshow.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("noshow.submit")}
          </button>
        </fieldset>
      </form>
    </>
  );
}

function IncompleteService({ id, online, onRecorded }: { id: string; online: boolean; onRecorded: () => void }) {
  const { client } = useSession();
  const [visitId, setVisitId] = useState("");
  const [loaded, setLoaded] = useState<AppointmentView | null>(null);
  const [otherReferral, setOtherReferral] = useState(false);
  const [reason, setReason] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = loaded !== null && loaded.referral_id === id && reason.trim() !== "" && rationale.trim() !== "";

  const lookup = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || visitId.trim() === "") return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    setOtherReferral(false);
    setLoaded(null);
    try {
      const appt = await client.appointment(visitId.trim());
      if (appt.referral_id !== id) setOtherReferral(true);
      else setLoaded(appt);
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("incomplete.lookupFailed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || loaded === null) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    const body: IncompleteServiceIn = { reason: reason.trim(), rationale: rationale.trim(), expected_version: loaded.version };
    try {
      await client.markServiceIncomplete(loaded.id, body);
      setNotice(t("incomplete.recorded"));
      setLoaded(null);
      setVisitId("");
      setReason("");
      setRationale("");
      onRecorded();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("incomplete.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("incomplete.title")}</h2>
      <p>{t("incomplete.help")}</p>
      {!online && <p role="status">{t("incomplete.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      {otherReferral && <p role="status">{t("incomplete.otherReferral")}</p>}
      <form onSubmit={(e) => void lookup(e)}>
        <p>
          <label>
            {t("incomplete.id")} <input value={visitId} onChange={(e) => setVisitId(e.target.value)} size={40} autoComplete="off" />
          </label>
        </p>
        <button type="submit" disabled={!online || busy || visitId.trim() === ""}>
          {t("incomplete.lookup")}
        </button>
      </form>
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("incomplete.title")}</legend>
          <p>
            <label>
              {t("incomplete.reason")} <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <p>
            <label>
              {t("incomplete.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("incomplete.submit")}
          </button>
        </fieldset>
      </form>
    </>
  );
}

function RescheduleVisit({ id, version, online, onRecorded }: { id: string; version: number | null; online: boolean; onRecorded: () => void }) {
  const { client } = useSession();
  const keys = useRef(new Map<string, string>());
  const [visitId, setVisitId] = useState("");
  const [loaded, setLoaded] = useState<AppointmentView | null>(null);
  const [otherReferral, setOtherReferral] = useState(false);
  const [clinicianId, setClinicianId] = useState("");
  const [start, setStart] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = loaded !== null && loaded.referral_id === id && version !== null && clinicianId.trim() !== "" && start.trim() !== "" && rationale.trim() !== "";

  const lookup = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || visitId.trim() === "") return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    setOtherReferral(false);
    setLoaded(null);
    try {
      const appt = await client.appointment(visitId.trim());
      if (appt.referral_id !== id) setOtherReferral(true);
      else setLoaded(appt);
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("reschedule.lookupFailed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || loaded === null || version === null) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    const body: RescheduleIn = {
      clinician_id: clinicianId.trim(),
      start: start.trim(),
      rationale: rationale.trim(),
      expected_version: loaded.version,
      expected_referral_version: version,
    };
    const fingerprint = `${loaded.id}|${loaded.version}|${version}|${body.clinician_id}|${body.start}|${body.rationale}`;
    const key = keys.current.get(fingerprint) ?? newIdempotencyKey();
    keys.current.set(fingerprint, key);
    try {
      const result = await client.rescheduleAppointment(loaded.id, body, key);
      setNotice(t("reschedule.recorded", { id: result.replacement.id }));
      setLoaded(null);
      setVisitId("");
      setClinicianId("");
      setStart("");
      setRationale("");
      onRecorded();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("reschedule.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("reschedule.title")}</h2>
      <p>{t("reschedule.help")}</p>
      {!online && <p role="status">{t("reschedule.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      {otherReferral && <p role="status">{t("reschedule.otherReferral")}</p>}
      <form onSubmit={(e) => void lookup(e)}>
        <p>
          <label>
            {t("reschedule.id")} <input value={visitId} onChange={(e) => setVisitId(e.target.value)} size={40} autoComplete="off" />
          </label>
        </p>
        <button type="submit" disabled={!online || busy || visitId.trim() === ""}>
          {t("reschedule.lookup")}
        </button>
      </form>
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("reschedule.title")}</legend>
          <p>
            <label>
              {t("reschedule.clinician")} <input value={clinicianId} onChange={(e) => setClinicianId(e.target.value)} maxLength={64} size={40} autoComplete="off" />
            </label>
          </p>
          <p>
            <label>
              {t("reschedule.start")} <input value={start} onChange={(e) => setStart(e.target.value)} size={40} autoComplete="off" />
            </label>
          </p>
          <p>
            <label>
              {t("reschedule.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("reschedule.submit")}
          </button>
        </fieldset>
      </form>
    </>
  );
}

function CancelAppointment({ id, online, onRecorded }: { id: string; online: boolean; onRecorded: () => void }) {
  const { client } = useSession();
  const keys = useRef(new Map<string, string>());
  const [appointmentId, setAppointmentId] = useState("");
  const [loaded, setLoaded] = useState<AppointmentView | null>(null);
  const [otherReferral, setOtherReferral] = useState(false);
  const [category, setCategory] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const canLookup = appointmentId.trim() !== "";
  const canCancel = loaded !== null && loaded.referral_id === id && category !== "" && rationale.trim() !== "";

  const lookup = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !canLookup) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    setOtherReferral(false);
    setLoaded(null);
    setCategory("");
    setRationale("");
    try {
      const appt = await client.appointment(appointmentId.trim());
      if (appt.referral_id !== id) {
        setOtherReferral(true);
      } else {
        setLoaded(appt);
      }
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("cancel.lookupFailed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !canCancel || loaded === null || loaded.referral_id !== id) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    const body: CancelIn = { category, rationale: rationale.trim(), expected_version: loaded.version };
    const fingerprint = `${loaded.id}|${loaded.version}|${body.category}|${body.rationale}`;
    const key = keys.current.get(fingerprint) ?? newIdempotencyKey();
    keys.current.set(fingerprint, key);
    try {
      const result = await client.cancelAppointment(loaded.id, body, key);
      setNotice(result.message || t("cancel.recorded"));
      setLoaded(null);
      setAppointmentId("");
      setCategory("");
      setRationale("");
      onRecorded();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("cancel.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("cancel.title")}</h2>
      <p>{t("cancel.help")}</p>
      {!online && <p role="status">{t("cancel.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      {otherReferral && <p role="status">{t("cancel.otherReferral")}</p>}
      <form onSubmit={(e) => void lookup(e)}>
        <fieldset>
          <legend>{t("cancel.lookupLegend")}</legend>
          <p>
            <label>
              {t("cancel.id")} <input value={appointmentId} onChange={(e) => setAppointmentId(e.target.value)} size={40} autoComplete="off" />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !canLookup}>
            {t("cancel.lookup")}
          </button>
        </fieldset>
      </form>
      {loaded && loaded.referral_id === id && (
        <>
          <dl>
            <dt>{t("cancel.when")}</dt>
            <dd>{formatDateTime(loaded.start)}</dd>
            <dt>{t("cancel.state")}</dt>
            <dd>{loaded.display_state}</dd>
            <dt>{t("cancel.clinician")}</dt>
            <dd>{loaded.clinician_id}</dd>
          </dl>
          <form onSubmit={(e) => void submit(e)}>
            <fieldset>
              <legend>{t("cancel.legend")}</legend>
              <p>
                <label>
                  {t("cancel.category")}{" "}
                  <select value={category} onChange={(e) => setCategory(e.target.value)}>
                    <option value="">{t("cancel.category.choose")}</option>
                    {CANCEL_CATEGORIES.map((c) => (
                      <option key={c} value={c}>
                        {categoryText(c)}
                      </option>
                    ))}
                  </select>
                </label>
              </p>
              <p>
                <label>
                  {t("cancel.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
                </label>
              </p>
              <button type="submit" disabled={!online || busy || !canCancel}>
                {t("cancel.submit")}
              </button>
            </fieldset>
          </form>
        </>
      )}
    </>
  );
}
