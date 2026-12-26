import { useState, type FormEvent } from "react";
import type { DisclosureItem, DisclosurePage } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

/** Pages fetched after the first. The list response has no row id, so a later page is appended and not filtered. */
interface More {
  base: string;
  rows: DisclosureItem[];
  next: string | null;
  failed: boolean;
  busy: boolean;
}

/** One patient's disclosure log. The page cannot know the caller's role from an opaque token, so it shows what the API returns
 *  and the API's refusal. There is no directory: the reference is one the service already uses. The list is complete only when
 *  `next_cursor` is null, and the page always says what the log covers, because an empty list proves nothing by itself. */
export function Disclosures() {
  const { client } = useSession();
  const online = useOnline();
  const [draft, setDraft] = useState("");
  const [asked, setAsked] = useState<string | null>(null);
  const [page, reload] = useLoad(async () => (asked ? client.disclosures(asked) : null), asked ?? "");
  const [more, setMore] = useState<More | null>(null);

  const first = asked && page.status === "ok" ? page.data : null;
  const base = first ? `${asked}:${first.items.map((r) => rowKey(r)).join(";")}:${first.next_cursor ?? ""}` : "";
  const extra = first && more && more.base === base ? more : null;
  const items = first ? [...first.items, ...(extra?.rows ?? [])] : [];
  const next = first ? (extra ? extra.next : first.next_cursor) : null;
  const ref = draft.trim();

  const lookUp = (e: FormEvent) => {
    e.preventDefault();
    if (!online || ref === "") return;
    setMore(null);
    if (ref === asked) reload();
    else setAsked(ref);
  };

  async function showMore() {
    if (!first || !next || !asked) return;
    const prior = extra ?? { base, rows: [], next, failed: false, busy: false };
    setMore({ ...prior, failed: false, busy: true });
    try {
      const fetched: DisclosurePage = await client.disclosures(asked, next);
      setMore({ base, rows: [...prior.rows, ...fetched.items], next: fetched.next_cursor, failed: false, busy: false });
    } catch {
      setMore({ ...prior, failed: true, busy: false });
    }
  }

  return (
    <section aria-labelledby="disc-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="disc-h">{t("disc.title")}</h1>
      <p>{t("disc.help")}</p>
      {!online && <p role="status">{t("disc.offline")}</p>}
      <form onSubmit={lookUp}>
        <p>
          <label>
            {t("disc.ref")}{" "}
            <input value={draft} onChange={(e) => setDraft(e.target.value)} maxLength={64} size={40} autoComplete="off" />
          </label>
        </p>
        <button type="submit" disabled={!online || ref === ""}>
          {t("disc.lookup")}
        </button>
      </form>
      {asked && page.status === "loading" && <Loading />}
      {asked && page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {first && (
        <>
          <p>{t("disc.for", { ref: first.patient_ref })}</p>
          <p role="status">{next ? t("disc.incomplete") : t("disc.complete")}</p>
          {items.length === 0 ? (
            <p>{t("disc.none")}</p>
          ) : (
            <table>
              <caption>{t("disc.caption")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("disc.col.at")}</th>
                  <th scope="col">{t("disc.col.to")}</th>
                  <th scope="col">{t("disc.col.purpose")}</th>
                  <th scope="col">{t("disc.col.by")}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((r, i) => (
                  <tr key={`${rowKey(r)}|${i}`}>
                    <th scope="row">{formatDateTime(r.at)}</th>
                    <td>{r.disclosed_to}</td>
                    <td>{r.purpose}</td>
                    <td>{r.by}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {extra?.failed && <p role="alert">{t("disc.moreFailed")}</p>}
          {next && (
            <p>
              <button type="button" disabled={!online || extra?.busy} onClick={() => void showMore()}>
                {t("disc.more")}
              </button>
            </p>
          )}
          <h2>{t("disc.recorded")}</h2>
          <ul>
            {first.recorded.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <h2>{t("disc.notRecorded")}</h2>
          <ul>
            {first.not_recorded.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function rowKey(r: DisclosureItem): string {
  return `${r.at}|${r.by}|${r.disclosed_to}|${r.purpose}`;
}
