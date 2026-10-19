import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime, list } from "../components/format";
import { t } from "../i18n";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

export function Workspace() {
  const { client } = useSession();
  const [state, reload] = useLoad(() => client.workspace(), "workspace");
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
          {state.data.queue.length === 0 ? (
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
                {state.data.queue.map((r) => (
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
