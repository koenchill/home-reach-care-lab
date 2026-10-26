import { useState, type FormEvent } from "react";
import type { ReferralList, ReferralListItem } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

const STATES = ["received", "validation_pending", "ready", "needs_clinical_review", "on_hold", "scheduled", "completed", "closed"] as const;

interface More {
  base: string;
  rows: ReferralListItem[];
  next: string | null;
  failed: boolean;
  busy: boolean;
}

function stateText(state: string): string {
  if (state === "received") return t("refs.state.received");
  if (state === "validation_pending") return t("refs.state.validation_pending");
  if (state === "ready") return t("refs.state.ready");
  if (state === "needs_clinical_review") return t("refs.state.needs_clinical_review");
  if (state === "on_hold") return t("refs.state.on_hold");
  if (state === "scheduled") return t("refs.state.scheduled");
  if (state === "completed") return t("refs.state.completed");
  if (state === "closed") return t("refs.state.closed");
  return t("refs.state.other", { state });
}

/** Referrals in one state, or every state. The workspace stays the open queue. This list never shows a score.
 *  It is complete only when `next_cursor` is null. The page cannot know the caller's role, so it shows the API's refusal. */
export function ReferralList() {
  const { client } = useSession();
  const online = useOnline();
  const [draft, setDraft] = useState("");
  const [state, setState] = useState("");
  const [page, reload] = useLoad(() => client.referrals(state || undefined), `refs:${state}`);
  const [more, setMore] = useState<More | null>(null);

  const first = page.status === "ok" ? page.data : null;
  const base = first ? `${state}:${first.items.map((r) => r.id).join(";")}:${first.next_cursor ?? ""}` : "";
  const extra = first && more && more.base === base ? more : null;
  const items = first ? [...first.items, ...(extra?.rows ?? [])] : [];
  const next = first ? (extra ? extra.next : first.next_cursor) : null;

  const show = (e: FormEvent) => {
    e.preventDefault();
    if (!online) return;
    setMore(null);
    if (draft === state) reload();
    else setState(draft);
  };

  async function showMore() {
    if (!first || !next || !online) return;
    const prior = extra ?? { base, rows: [], next, failed: false, busy: false };
    setMore({ ...prior, failed: false, busy: true });
    try {
      const fetched: ReferralList = await client.referrals(state || undefined, next);
      setMore({ base, rows: [...prior.rows, ...fetched.items], next: fetched.next_cursor, failed: false, busy: false });
    } catch {
      setMore({ ...prior, failed: true, busy: false });
    }
  }

  return (
    <section aria-labelledby="refs-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="refs-h">{t("refs.title")}</h1>
      <p>{t("refs.help")}</p>
      {!online && <p role="status">{t("refs.offline")}</p>}
      <form onSubmit={show}>
        <p>
          <label>
            {t("refs.stateLabel")}{" "}
            <select value={draft} onChange={(e) => setDraft(e.target.value)}>
              <option value="">{t("refs.state.any")}</option>
              {STATES.map((s) => (
                <option key={s} value={s}>
                  {stateText(s)}
                </option>
              ))}
            </select>
          </label>
        </p>
        <button type="submit" disabled={!online}>
          {t("refs.show")}
        </button>
      </form>
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {first && items.length === 0 && <p>{t("refs.empty")}</p>}
      {first && items.length > 0 && (
        <table>
          <caption>{t("refs.caption")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("refs.col.id")}</th>
              <th scope="col">{t("refs.col.service")}</th>
              <th scope="col">{t("refs.col.state")}</th>
              <th scope="col">{t("refs.col.priority")}</th>
              <th scope="col">{t("refs.col.waiting")}</th>
              <th scope="col">{t("refs.col.hold")}</th>
              <th scope="col">{t("refs.col.next")}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((row) => (
              <tr key={row.id}>
                <th scope="row">
                  <a href={`#/referrals/${encodeURIComponent(row.id)}`}>{row.id}</a>
                </th>
                <td>{row.service}</td>
                <td>{stateText(row.state)}</td>
                <td>{row.service_priority}</td>
                <td>{row.waiting_days}</td>
                <td>{row.hold_reason ?? t("common.none")}</td>
                <td>{row.next_action}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {first && next === null && <p>{t("refs.complete")}</p>}
      {first && next !== null && (
        <>
          <p>{t("refs.incomplete")}</p>
          <button type="button" onClick={() => void showMore()} disabled={!online || extra?.busy === true}>
            {t("refs.next")}
          </button>
          {extra?.failed && <p role="alert">{t("refs.nextFailed")}</p>}
        </>
      )}
    </section>
  );
}
