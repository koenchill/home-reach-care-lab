import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

function statusText(status: string): string {
  if (status === "open") return t("gates.status.open");
  return t("gates.status.other", { status });
}

/** Read-only list of the ten roadmap rows. The page does not close one. */
export function OpenWork() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.openWork(), "open-work");
  const data = page.status === "ok" ? page.data : null;

  return (
    <section aria-labelledby="openwork-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="openwork-h">{t("openwork.title")}</h1>
      <p>{t("openwork.help")}</p>
      {!online && <p role="status">{t("openwork.offline")}</p>}
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {data && (
        <>
          <p>
            <button type="button" onClick={reload} disabled={!online}>
              {t("openwork.refresh")}
            </button>
          </p>
          <p>{t("openwork.count", { open: String(data.open_count), signed: String(data.signed_count) })}</p>
          {data.rows.length === 0 ? (
            <p>{t("openwork.none")}</p>
          ) : (
            <table>
              <caption>{t("openwork.caption")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("openwork.col.id")}</th>
                  <th scope="col">{t("openwork.col.status")}</th>
                  <th scope="col">{t("openwork.col.does")}</th>
                  <th scope="col">{t("openwork.col.held")}</th>
                </tr>
              </thead>
              <tbody>
                {data.rows.map((row) => (
                  <tr key={row.id}>
                    <th scope="row">{row.id}</th>
                    <td>{statusText(row.status)}</td>
                    <td>{row.repo_does}</td>
                    <td>{row.stays_open}</td>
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
