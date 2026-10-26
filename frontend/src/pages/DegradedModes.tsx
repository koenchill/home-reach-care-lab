import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { list } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

function scoringText(scoring: string): string {
  if (scoring === "disabled") return t("degraded.scoring.disabled");
  if (scoring === "unavailable") return t("degraded.scoring.unavailable");
  if (scoring === "shadow") return t("degraded.scoring.shadow");
  if (scoring === "display") return t("degraded.scoring.display");
  return t("degraded.scoring.other", { scoring });
}

/** Read-only catalog. Only `current.scoring` is this server's state. The rows are not a live outage report. */
export function DegradedModes() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.degradedModes(), "degraded-modes");
  const data = page.status === "ok" ? page.data : null;

  return (
    <section aria-labelledby="degraded-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="degraded-h">{t("degraded.title")}</h1>
      <p>{t("degraded.help")}</p>
      {!online && <p role="status">{t("degraded.offline")}</p>}
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {data && (
        <>
          <p>
            <button type="button" onClick={reload} disabled={!online}>
              {t("degraded.refresh")}
            </button>
          </p>
          <p>
            {t("degraded.scoring")}: {scoringText(data.current.scoring)}
          </p>
          {data.modes.length === 0 ? (
            <p>{t("degraded.none")}</p>
          ) : (
            <table>
              <caption>{t("degraded.caption")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("degraded.col.dependency")}</th>
                  <th scope="col">{t("degraded.col.if")}</th>
                  <th scope="col">{t("degraded.col.message")}</th>
                  <th scope="col">{t("degraded.col.continues")}</th>
                  <th scope="col">{t("degraded.col.stops")}</th>
                  <th scope="col">{t("degraded.col.never")}</th>
                  <th scope="col">{t("degraded.col.owner")}</th>
                  <th scope="col">{t("degraded.col.check")}</th>
                </tr>
              </thead>
              <tbody>
                {data.modes.map((m) => (
                  <tr key={m.dependency}>
                    <th scope="row">{m.dependency}</th>
                    <td>{m.condition}</td>
                    <td>{m.staff_message}</td>
                    <td>{list(m.continues)}</td>
                    <td>{list(m.stops)}</td>
                    <td>{list(m.never)}</td>
                    <td>{m.owner_role}</td>
                    <td>{m.recovery_check}</td>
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
