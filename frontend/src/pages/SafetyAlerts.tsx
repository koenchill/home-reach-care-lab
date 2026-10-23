import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import type { SafetyAlert, SafetyAlerts as AlertList, SafetyOutcome } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";

const POLL_MS = 30_000;
const OUTCOMES: readonly SafetyOutcome[] = ["safe", "unreachable_escalated", "emergency_called"];

const asApiError = (e: unknown): ApiError => (e instanceof ApiError ? e : new ApiError("unknown_error", String(e), 0, ""));
const words = (s: string): string => s.replaceAll("_", " ");

function outcomeText(o: SafetyOutcome | null): string {
  switch (o) {
    case "safe":
      return t("safety.outcome.safe");
    case "unreachable_escalated":
      return t("safety.outcome.unreachable_escalated");
    case "emergency_called":
      return t("safety.outcome.emergency_called");
    default:
      return t("common.none");
  }
}

function statusText(a: SafetyAlert): string {
  switch (a.level) {
    case "primary":
      return t("safety.level.primary");
    case "backup":
      return t("safety.level.backup");
    case "welfare_check":
      return t("safety.level.welfare_check");
    case "acknowledged":
      return t("safety.level.acknowledged", { by: a.acknowledged_by ?? t("common.none") });
    case "closed":
      return t("safety.level.closed", { outcome: outcomeText(a.disposition), by: a.disposition_by ?? t("common.none") });
  }
}

/** Lone-worker alerts for the on-call supervisor and the operations leader. The list is refreshed while the page is open, and says so
 *  plainly when it could not be: an out-of-date list of people who may be in danger must never look current. It does not contact anyone. */
export function SafetyAlerts() {
  const { client } = useSession();
  const online = useOnline();
  const [data, setData] = useState<AlertList | null>(null);
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [closing, setClosing] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const latest = useRef(0);

  const refresh = useCallback(() => {
    const n = ++latest.current;
    client.safetyAlerts().then(
      (d) => {
        if (n !== latest.current) return; // a newer request has been made: never show an older answer over it
        setData(d);
        setLoadError(null);
      },
      (e: unknown) => {
        if (n === latest.current) setLoadError(asApiError(e));
      },
    );
  }, [client]);

  useEffect(() => {
    refresh();
    const id = setInterval(refresh, POLL_MS);
    return () => {
      clearInterval(id);
      latest.current += 1; // ignore anything still in flight after the page is left
    };
  }, [refresh, online]);

  const run = async (action: () => Promise<string>) => {
    if (busy) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    try {
      setNotice(await action());
      setClosing(null);
      refresh();
    } catch (e) {
      setFailure(t("safety.failed", { message: asApiError(e).message }));
    } finally {
      setBusy(false);
    }
  };

  const disabled = !online || busy;

  return (
    <section aria-labelledby="safety-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="safety-h">{t("safety.title")}</h1>
      <p>{t("safety.help")}</p>
      {!online && <p role="alert">{t("safety.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      {!data && !loadError && <Loading />}
      {!data && loadError && <ErrorNotice error={loadError} onRetry={refresh} />}
      {data && loadError && <p role="alert">{t("safety.stale", { at: formatDateTime(data.as_of) })}</p>}
      {data && (
        <>
          {!loadError && <p className="hint">{t("safety.updated", { at: formatDateTime(data.as_of) })}</p>}
          <p>
            <button type="button" onClick={refresh}>
              {t("safety.refresh")}
            </button>
          </p>
          <p className="hint">{t("safety.clocks", { grace: data.clocks_minutes.grace, primary: data.clocks_minutes.primary_ack, backup: data.clocks_minutes.backup_ack })}</p>
          {data.alerts.length === 0 ? (
            <p>{t("safety.none")}</p>
          ) : (
            <table>
              <caption>{t("safety.caption")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("safety.col.alert")}</th>
                  <th scope="col">{t("safety.col.visit")}</th>
                  <th scope="col">{t("safety.col.where")}</th>
                  <th scope="col">{t("safety.col.open")}</th>
                  <th scope="col">{t("safety.col.status")}</th>
                  <th scope="col">{t("safety.col.action")}</th>
                </tr>
              </thead>
              <tbody>
                {data.alerts.map((a) => (
                  <tr key={a.id}>
                    <th scope="row">{a.id}</th>
                    <td>{t("safety.visit", { appointment: a.appointment_id, clinician: a.clinician_id, end: formatDateTime(a.planned_end) })}</td>
                    <td>{a.last_known_location_ref || t("common.none")}</td>
                    <td>{t("safety.minutes", { count: a.minutes_open })}</td>
                    <td>
                      <span>{statusText(a)}</span>
                      {a.respond_now && (
                        <>
                          <br />
                          <strong>{t("safety.respond", { who: words(a.respond_now) })}</strong>
                        </>
                      )}
                      {a.disposition_note && (
                        <>
                          <br />
                          <span>{a.disposition_note}</span>
                        </>
                      )}
                    </td>
                    <td>
                      {a.state === "open" && (
                        <button type="button" disabled={disabled} onClick={() => void run(() => client.acknowledgeAlert(a.id).then(() => t("safety.acknowledged", { id: a.id })))}>
                          {t("safety.acknowledge", { id: a.id })}
                        </button>
                      )}{" "}
                      {a.state !== "closed" && (
                        <button type="button" disabled={disabled} onClick={() => setClosing(a.id)}>
                          {t("safety.close", { id: a.id })}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {closing && (
            <CloseForm
              key={closing}
              id={closing}
              disabled={disabled}
              onCancel={() => setClosing(null)}
              onSubmit={(outcome, comment) => run(() => client.closeAlert(closing, { outcome, comment }).then(() => t("safety.closed", { id: closing })))}
            />
          )}
          <h2>{t("safety.limits")}</h2>
          <ul>
            {data.limits.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function CloseForm(p: { id: string; disabled: boolean; onSubmit: (o: SafetyOutcome, comment: string) => Promise<void>; onCancel: () => void }) {
  const [outcome, setOutcome] = useState<SafetyOutcome | null>(null);
  const [comment, setComment] = useState("");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (outcome) void p.onSubmit(outcome, comment.trim());
  };
  return (
    <form onSubmit={submit}>
      <fieldset>
        <legend>{t("safety.outcome.legend", { id: p.id })}</legend>
        {OUTCOMES.map((o) => (
          <label key={o}>
            <input type="radio" name="outcome" checked={outcome === o} onChange={() => setOutcome(o)} /> {outcomeText(o)}{" "}
          </label>
        ))}
      </fieldset>
      <p>
        <label>
          {t("safety.outcome.comment")} <input value={comment} onChange={(e) => setComment(e.target.value)} maxLength={300} size={60} />
        </label>
      </p>
      <p className="hint">{t("safety.outcome.permanent")}</p>
      <button type="submit" disabled={p.disabled || outcome === null}>
        {t("safety.outcome.submit")}
      </button>{" "}
      <button type="button" onClick={p.onCancel}>
        {t("common.cancel")}
      </button>
    </form>
  );
}
