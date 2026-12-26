import { useEffect, useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import type { OfflineAction, QueuedEvent } from "../api/types";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { OfflineError, STALE_AFTER_MS, NOTE_MAX } from "../offline/queue";
import { useOfflineSnapshot } from "../offline/useOffline";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";

const SHIFT_MS = 8 * 60 * 60 * 1000;

function actionLabel(a: OfflineAction): string {
  switch (a) {
    case "check_in":
      return t("visits.action.check_in");
    case "check_out":
      return t("visits.action.check_out");
    case "visit_note":
      return t("visits.action.visit_note");
  }
}

function reasonFor(e: unknown): string {
  if (e instanceof OfflineError) {
    if (e.code === "lease_ended" || e.code === "no_lease") return t("visits.reason.ended");
    if (e.code === "bad_state") return t("visits.reason.state");
    if (e.code === "bad_note") return t("visits.reason.note");
  }
  return t("visits.reason.other");
}

const describe = (e: QueuedEvent) => ({ action: actionLabel(e.action), id: e.appointment_id, at: formatDateTime(e.occurred_at) });

/** The clinician's visits for the shift, usable without a connection (INT-7). Events recorded here wait in memory and are sent when the
 *  device is back online; the server decides what is accepted. Nothing is stored on the device, and the page says so. */
export function MyVisits() {
  const { client, offline } = useSession();
  const online = useOnline();
  const snap = useOfflineSnapshot();
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [noteFor, setNoteFor] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(id);
  }, []);

  const waiting = snap.pending.length;

  const load = async () => {
    if (busy || waiting > 0) return;
    setBusy(true);
    setFailure(null);
    try {
      const grant = await client.offlineLease(offline.deviceId, new Date(Date.now() + SHIFT_MS).toISOString());
      const schedule = await client.offlineSchedule();
      offline.start(grant, schedule.visits);
    } catch (x) {
      const message = x instanceof ApiError ? x.message : x instanceof OfflineError ? reasonFor(x) : String(x);
      setFailure(t("visits.load.failed", { message }));
    } finally {
      setBusy(false);
    }
  };

  const record = (action: OfflineAction, appointmentId: string, text?: string): boolean => {
    setFailure(null);
    try {
      offline.record(action, appointmentId, text);
      return true;
    } catch (x) {
      setFailure(t("visits.error", { reason: reasonFor(x) }));
      return false;
    }
  };

  const submitNote = (e: FormEvent) => {
    e.preventDefault();
    if (noteFor && record("visit_note", noteFor, note)) {
      setNoteFor(null);
      setNote("");
    }
  };

  const stale = snap.verifiedAt !== null && now - snap.verifiedAt > STALE_AFTER_MS;

  return (
    <section aria-labelledby="mv-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="mv-h">{t("visits.title")}</h1>
      <p>{t("visits.help")}</p>
      {!online && <p role="status">{t("visits.offline")}</p>}
      {failure && <p role="alert">{failure}</p>}
      {waiting > 0 && <p role="status">{t("visits.waiting", { count: waiting })}</p>}
      {snap.leaseEnded && <p role="alert">{t("visits.lease.ended")}</p>}
      {snap.hasLease && !snap.leaseEnded && snap.leaseEndsAt !== null && <p>{t("visits.lease", { until: formatDateTime(new Date(snap.leaseEndsAt).toISOString()) })}</p>}
      {snap.verifiedAt !== null && <p>{t("visits.verified", { at: formatDateTime(new Date(snap.verifiedAt).toISOString()) })}</p>}
      {stale && <p role="status">{t("visits.stale")}</p>}

      <p>
        <button type="button" disabled={!online || busy || waiting > 0} onClick={() => void load()}>
          {t("visits.load")}
        </button>{" "}
        {busy && <span role="status">{t("visits.loading")}</span>}
        {!busy && waiting > 0 && <span className="hint">{t("visits.load.blocked")}</span>}
        {!busy && waiting === 0 && !online && <span className="hint">{t("visits.load.offline")}</span>}
      </p>

      {snap.hasLease && !snap.leaseEnded && (
        <>
          {snap.visits.length === 0 ? (
            <p>{t("visits.none")}</p>
          ) : (
            <table>
              <caption>{t("visits.caption")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("visits.col.time")}</th>
                  <th scope="col">{t("visits.col.referral")}</th>
                  <th scope="col">{t("visits.col.state")}</th>
                  <th scope="col">{t("visits.col.action")}</th>
                </tr>
              </thead>
              <tbody>
                {snap.visits.map((v) => {
                  const state = offline.effectiveState(v.appointment_id) ?? v.state;
                  const queued = snap.pending.some((e) => e.appointment_id === v.appointment_id);
                  const id = v.appointment_id;
                  return (
                    <tr key={id}>
                      <th scope="row">{formatDateTime(v.start)}</th>
                      <td>{v.referral_id}</td>
                      <td>
                        {state.replaceAll("_", " ")} {queued && <span>{t("visits.queued")}</span>}
                      </td>
                      <td>
                        <button type="button" disabled={!offline.canRecord("check_in", id)} onClick={() => record("check_in", id)}>
                          {t("visits.checkIn", { id })}
                        </button>{" "}
                        <button type="button" disabled={!offline.canRecord("check_out", id)} onClick={() => record("check_out", id)}>
                          {t("visits.checkOut", { id })}
                        </button>{" "}
                        <button type="button" disabled={!offline.canRecord("visit_note", id)} onClick={() => setNoteFor(id)}>
                          {t("visits.note", { id })}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </>
      )}

      {noteFor && snap.hasLease && !snap.leaseEnded && (
        <form onSubmit={submitNote}>
          <p>
            <label>
              {t("visits.note.label", { id: noteFor })} <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={NOTE_MAX} size={60} />
            </label>
          </p>
          <button type="submit" disabled={note.trim() === ""}>
            {t("visits.note.submit")}
          </button>{" "}
          <button
            type="button"
            onClick={() => {
              setNoteFor(null);
              setNote("");
            }}
          >
            {t("common.cancel")}
          </button>
        </form>
      )}

      {waiting > 0 && (
        <>
          <h2>{t("visits.pending")}</h2>
          <ul>
            {snap.pending.map((e) => (
              <li key={e.client_event_id}>
                {t("visits.event", describe(e))}
                {e.action === "visit_note" && e.payload.text ? `: ${e.payload.text}` : ""}
              </li>
            ))}
          </ul>
        </>
      )}

      {snap.problems.length > 0 && (
        <>
          <h2>{t("visits.problems")}</h2>
          <p>{t("visits.problems.help")}</p>
          <ul>
            {snap.problems.map((p) => (
              <li key={p.event.client_event_id}>
                {t("visits.problem", { ...describe(p.event), detail: p.detail })}{" "}
                {p.event.payload.text && <span>{t("visits.problem.note", { text: p.event.payload.text })} </span>}
                <button type="button" onClick={() => offline.dismissProblem(p.event.client_event_id)}>
                  {t("visits.dismiss", describe(p.event))}
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
