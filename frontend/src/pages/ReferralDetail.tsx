import { useRef, useState } from "react";
import { ApiError, newIdempotencyKey } from "../api/client";
import type { BookResult, Slot } from "../api/types";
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

      <h2>{t("detail.slots")}</h2>
      <p>{t("detail.slots.note")}</p>
      {!online && <p role="status">{t("detail.book.offline")}</p>}
      {booked && (
        <p role="status">
          {booked.appointment.display_state}. {t("detail.book.pending")}
        </p>
      )}
      {bookError && <p role="alert">{bookError}</p>}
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
