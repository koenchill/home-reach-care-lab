import { useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import type { IdentityReviewItem, IdentityReviewPage } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

type Decision = "link" | "distinct";

/** Pages fetched after the first. Keyed by the first page's ids, so a refresh never shows them beside a newer first page. */
interface More {
  base: string;
  rows: IdentityReviewItem[];
  next: string | null;
  failed: boolean;
  busy: boolean;
}

function reasonText(reason: string): string {
  if (reason === "possible_duplicate") return t("identity.reason.possible_duplicate");
  if (reason === "identifier_conflict") return t("identity.reason.identifier_conflict");
  return t("identity.reason.other", { reason });
}

/** Pending identity reviews for a coordinator. The page cannot know the caller's role from an opaque token, so it shows what the
 *  API returns and the API's refusal. It does not show identifiers: the list endpoint does not return them. */
export function IdentityReviews() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.identityReviews(), "identity-reviews");
  const [more, setMore] = useState<More | null>(null);
  const [deciding, setDeciding] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const first = page.status === "ok" ? page.data : null;
  const base = first ? first.items.map((r) => r.id).join(",") : "";
  const extra = first && more && more.base === base ? more : null;
  const items = first ? [...first.items, ...(extra?.rows ?? [])] : [];
  const next = first ? (extra ? extra.next : first.next_cursor) : null;
  const guidance = items.find((r) => r.guidance)?.guidance ?? "";

  async function showMore() {
    if (!first || !next) return;
    const prior = extra ?? { base, rows: [], next, failed: false, busy: false };
    setMore({ ...prior, failed: false, busy: true });
    try {
      const fetched: IdentityReviewPage = await client.identityReviews(next);
      const seen = new Set([...first.items, ...prior.rows].map((r) => r.id));
      setMore({ base, rows: [...prior.rows, ...fetched.items.filter((r) => !seen.has(r.id))], next: fetched.next_cursor, failed: false, busy: false });
    } catch {
      setMore({ ...prior, failed: true, busy: false });
    }
  }

  const run = async (action: () => Promise<string>) => {
    if (busy) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    try {
      setNotice(await action());
      setDeciding(null);
      setMore(null);
      reload();
    } catch (e) {
      const err = e instanceof ApiError ? e : new ApiError("unknown_error", String(e), 0, "");
      setFailure(t("identity.failed", { message: err.message }));
    } finally {
      setBusy(false);
    }
  };

  const disabled = !online || busy;

  return (
    <section aria-labelledby="identity-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="identity-h">{t("identity.title")}</h1>
      <p>{t("identity.help")}</p>
      <p className="hint">{t("identity.ticket")}</p>
      {!online && <p role="status">{t("identity.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {page.status === "ok" && (
        <>
          <p>
            <button type="button" onClick={() => { setMore(null); reload(); }}>
              {t("identity.refresh")}
            </button>
          </p>
          {guidance && <p>{guidance}</p>}
          {items.length === 0 ? (
            <p>{t("identity.none")}</p>
          ) : (
            <table>
              <caption>{t("identity.caption")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("identity.col.referral")}</th>
                  <th scope="col">{t("identity.col.reason")}</th>
                  <th scope="col">{t("identity.col.opened")}</th>
                  <th scope="col">{t("identity.col.action")}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((r) => (
                  <tr key={r.id}>
                    <th scope="row">
                      <a href={`#/referrals/${encodeURIComponent(r.referral_id)}`}>{r.referral_id}</a>
                    </th>
                    <td>{reasonText(r.reason)}</td>
                    <td>{formatDateTime(r.created_at)}</td>
                    <td>
                      <button type="button" disabled={disabled} onClick={() => setDeciding(r.id)}>
                        {t("identity.decide", { id: r.id })}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {extra?.failed && <p role="alert">{t("identity.moreFailed")}</p>}
          {next && (
            <p>
              <button type="button" disabled={extra?.busy} onClick={() => void showMore()}>
                {t("identity.more")}
              </button>
            </p>
          )}
          {deciding && (
            <DecisionForm
              key={deciding}
              id={deciding}
              disabled={disabled}
              onCancel={() => setDeciding(null)}
              onSubmit={(decision, rationale) =>
                run(() =>
                  client.decideIdentityReview(deciding, { decision, rationale }).then(() =>
                    decision === "link" ? t("identity.recorded.link", { id: deciding }) : t("identity.recorded.distinct", { id: deciding }),
                  ),
                )
              }
            />
          )}
        </>
      )}
    </section>
  );
}

function DecisionForm(p: { id: string; disabled: boolean; onSubmit: (decision: Decision, rationale: string) => Promise<void>; onCancel: () => void }) {
  const [decision, setDecision] = useState<Decision | null>(null);
  const [rationale, setRationale] = useState("");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const why = rationale.trim();
    if (decision && why) void p.onSubmit(decision, why);
  };
  return (
    <form onSubmit={submit}>
      <fieldset>
        <legend>{t("identity.decision.legend", { id: p.id })}</legend>
        <label>
          <input type="radio" name="identity-decision" checked={decision === "link"} onChange={() => setDecision("link")} /> {t("identity.decision.link")}
        </label>{" "}
        <label>
          <input type="radio" name="identity-decision" checked={decision === "distinct"} onChange={() => setDecision("distinct")} /> {t("identity.decision.distinct")}
        </label>
      </fieldset>
      <p>
        <label>
          {t("identity.decision.rationale")}{" "}
          <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
        </label>
      </p>
      <button type="submit" disabled={p.disabled || decision === null || rationale.trim() === ""}>
        {t("identity.decision.submit")}
      </button>{" "}
      <button type="button" onClick={p.onCancel}>
        {t("common.cancel")}
      </button>
    </form>
  );
}
