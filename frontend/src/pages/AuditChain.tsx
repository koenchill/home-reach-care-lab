import { useState } from "react";
import type { AuditPage, AuditRow } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

interface More {
  base: string;
  rows: AuditRow[];
  next: string | null;
  failed: boolean;
  busy: boolean;
}

/** This organization's audit chain, oldest first. Details are not on this response. Reading does not change the chain. */
export function AuditChain() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.audit(), "audit");
  const [more, setMore] = useState<More | null>(null);

  const first = page.status === "ok" ? page.data : null;
  const base = first ? `${first.items.map((r) => r.seq).join(";")}:${first.next_cursor ?? ""}` : "";
  const extra = first && more && more.base === base ? more : null;
  const items = first ? [...first.items, ...(extra?.rows ?? [])] : [];
  const next = first ? (extra ? extra.next : first.next_cursor) : null;

  async function showMore() {
    if (!first || !next || !online) return;
    const prior = extra ?? { base, rows: [], next, failed: false, busy: false };
    setMore({ ...prior, failed: false, busy: true });
    try {
      const fetched: AuditPage = await client.audit(next);
      setMore({ base, rows: [...prior.rows, ...fetched.items], next: fetched.next_cursor, failed: false, busy: false });
    } catch {
      setMore({ ...prior, failed: true, busy: false });
    }
  }

  return (
    <section aria-labelledby="chain-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="chain-h">{t("chain.title")}</h1>
      <p>{t("chain.help")}</p>
      {!online && <p role="status">{t("chain.offline")}</p>}
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {first && items.length === 0 && <p>{t("chain.empty")}</p>}
      {first && items.length > 0 && (
        <table>
          <caption>{t("chain.caption")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("chain.col.seq")}</th>
              <th scope="col">{t("chain.col.when")}</th>
              <th scope="col">{t("chain.col.kind")}</th>
              <th scope="col">{t("chain.col.actor")}</th>
              <th scope="col">{t("chain.col.action")}</th>
              <th scope="col">{t("chain.col.object")}</th>
              <th scope="col">{t("chain.col.purpose")}</th>
              <th scope="col">{t("chain.col.result")}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((row) => (
              <tr key={row.seq}>
                <th scope="row">{row.seq}</th>
                <td>{formatDateTime(row.ts)}</td>
                <td>{row.kind}</td>
                <td>{row.actor}</td>
                <td>{row.action}</td>
                <td>{row.object ?? t("common.none")}</td>
                <td>{row.purpose}</td>
                <td>{row.result}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {first && next === null && <p>{t("chain.complete")}</p>}
      {first && next !== null && (
        <>
          <p>{t("chain.incomplete")}</p>
          <button type="button" onClick={() => void showMore()} disabled={!online || extra?.busy === true}>
            {t("chain.next")}
          </button>
          {extra?.failed && <p role="alert">{t("chain.nextFailed")}</p>}
        </>
      )}
    </section>
  );
}