import { useState } from "react";
import type { QueueItem } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime, list } from "../components/format";
import { t } from "../i18n";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

/** Pages fetched after the first, belonging to one first page (`base` = its `as_of`). A reload brings a new first page,
 *  so rows loaded under an older one are never shown next to it. */
interface More {
  base: string;
  rows: QueueItem[];
  next: string | null;
  failed: boolean;
  busy: boolean;
}

export function Workspace() {
  const { client } = useSession();
  const [state, reload] = useLoad(() => client.workspace(), "workspace");
  const [more, setMore] = useState<More | null>(null);

  const first = state.status === "ok" ? state.data : null;
  const extra = first && more && more.base === first.as_of ? more : null;
  const queue = first ? [...first.queue, ...(extra?.rows ?? [])] : [];
  const next = first ? (extra ? extra.next : first.page.next_cursor) : null;

  async function showMore() {
    if (!first || !next) return;
    const base = first.as_of;
    const prior = extra ?? { base, rows: [], next, failed: false, busy: false };
    setMore({ ...prior, failed: false, busy: true });
    try {
      const page = await client.workspace(next);
      const seen = new Set([...first.queue, ...prior.rows].map((r) => r.id));
      setMore({ base, rows: [...prior.rows, ...page.queue.filter((r) => !seen.has(r.id))], next: page.page.next_cursor, failed: false, busy: false });
    } catch {
      setMore({ ...prior, failed: true, busy: false });
    }
  }

  return (
    <section aria-labelledby="ws-h">
      <h1 id="ws-h">{t("workspace.title")}</h1>
      {state.status === "loading" && <Loading />}
      {state.status === "error" && <ErrorNotice error={state.error} onRetry={reload} />}
      {state.status === "ok" && (
        <>
          <p>{t("workspace.order")}</p>
          <p>{t("workspace.summary", { count: state.data.summary.denominator, asOf: formatDateTime(state.data.as_of) })}</p>
          {state.data.summary.stale_holds.length > 0 && (
            <p role="status">{t("workspace.stale", { ids: list(state.data.summary.stale_holds) })}</p>
          )}
          {next && <p>{t("workspace.showing", { shown: queue.length, total: state.data.page.total_open })}</p>}
          {queue.length === 0 ? (
            <p>{t("workspace.empty")}</p>
          ) : (
            <table>
              <caption>{t("workspace.caption")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("workspace.col.id")}</th>
                  <th scope="col">{t("workspace.col.service")}</th>
                  <th scope="col">{t("workspace.col.priority")}</th>
                  <th scope="col">{t("workspace.col.state")}</th>
                  <th scope="col">{t("workspace.col.waiting")}</th>
                  <th scope="col">{t("workspace.col.next")}</th>
                  <th scope="col">{t("workspace.col.blocked")}</th>
                </tr>
              </thead>
              <tbody>
                {queue.map((r) => (
                  <tr key={r.id}>
                    <th scope="row">
                      <a href={`#/referrals/${encodeURIComponent(r.id)}`}>{r.id}</a>
                    </th>
                    <td>{r.service}</td>
                    <td>{r.service_priority}</td>
                    <td>{r.state}</td>
                    <td>{r.waiting_days}</td>
                    <td>{r.next_action}</td>
                    <td>{r.why_blocked ? blockedText(r.why_blocked) : t("common.none")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {extra?.failed && <p role="alert">{t("workspace.moreFailed")}</p>}
          {next && (
            <button type="button" onClick={() => void showMore()} disabled={extra?.busy === true}>
              {t("workspace.more")}
            </button>
          )}
        </>
      )}
    </section>
  );
}

function blockedText(b: { missing: string[]; expired: string[]; hold_reason: string | null }): string {
  const parts: string[] = [];
  if (b.missing.length) parts.push(t("detail.missing", { items: list(b.missing) }));
  if (b.expired.length) parts.push(t("detail.expired", { items: list(b.expired) }));
  if (b.hold_reason) parts.push(b.hold_reason);
  return parts.length ? parts.join("; ") : t("common.none");
}
