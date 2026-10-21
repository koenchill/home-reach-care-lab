import { useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import type { BreakGlassGrant } from "../api/types";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";

/** Time-boxed emergency access (ID-4 break-glass). The API decides who may take it and for which actions; this screen only asks,
 *  shows the result, and lets the holder end it early. Taking it is not idempotent, so the button is disabled while a request runs. */
export function EmergencyAccess() {
  const { client } = useSession();
  const online = useOnline();
  const [reason, setReason] = useState("");
  const [minutes, setMinutes] = useState("60");
  const [grant, setGrant] = useState<BreakGlassGrant | null>(null);
  const [ended, setEnded] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const fail = (e: unknown) => {
    const err = e instanceof ApiError ? e : new ApiError("unknown_error", String(e), 0, "");
    setFailure(t("access.failed", { message: err.message }));
  };

  const take = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setFailure(null);
    setEnded(null);
    try {
      setGrant(await client.takeBreakGlass({ reason: reason.trim(), minutes: Number(minutes) }));
      setReason("");
    } catch (x) {
      fail(x);
    } finally {
      setBusy(false);
    }
  };

  const end = async () => {
    if (busy || !grant) return;
    setBusy(true);
    setFailure(null);
    try {
      const done = await client.endBreakGlass(grant.id);
      setGrant(null);
      setEnded(done.id);
    } catch (x) {
      fail(x);
    } finally {
      setBusy(false);
    }
  };

  const reasonOk = reason.trim().length >= 10;
  const minutesNumber = Number(minutes);
  const minutesOk = Number.isInteger(minutesNumber) && minutesNumber >= 5 && minutesNumber <= 240;

  return (
    <section aria-labelledby="em-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="em-h">{t("emergency.title")}</h1>
      <p>{t("emergency.help")}</p>
      {!online && <p role="status">{t("access.offline")}</p>}
      {failure && <p role="alert">{failure}</p>}
      {ended && <p role="status">{t("emergency.ended", { id: ended })}</p>}
      {grant ? (
        <>
          <p role="status">{t("emergency.active", { id: grant.id, until: formatDateTime(grant.expires_at) })}</p>
          <button type="button" disabled={!online || busy} onClick={() => void end()}>
            {t("emergency.end")}
          </button>
        </>
      ) : (
        <form onSubmit={(e) => void take(e)}>
          <p className="hint">{t("emergency.privacy")}</p>
          <p>
            <label>
              {t("emergency.reason")} <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={300} size={60} />
            </label>
          </p>
          <p>
            <label>
              {t("emergency.minutes")} <input type="number" value={minutes} min={5} max={240} step={1} onChange={(e) => setMinutes(e.target.value)} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !reasonOk || !minutesOk}>
            {t("emergency.submit")}
          </button>
        </form>
      )}
    </section>
  );
}
