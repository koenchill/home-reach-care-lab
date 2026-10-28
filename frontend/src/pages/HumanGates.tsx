import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

function statusText(status: string): string {
  if (status === "open") return t("gates.status.open");
  return t("gates.status.other", { status });
}

/** Read-only list of the human gates. The page does not sign one. */
export function HumanGates() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.humanGates(), "human-gates");
  const data = page.status === "ok" ? page.data : null;

  return (
    <section aria-labelledby="gates-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="gates-h">{t("gates.title")}</h1>
      <p>{t("gates.help")}</p>
      {!online && <p role="status">{t("gates.offline")}</p>}
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {data && (
        <>
          <p>
            <button type="button" onClick={reload} disabled={!online}>
              {t("gates.refresh")}
            </button>
          </p>
          <p>{t("gates.count", { open: String(data.open_count), signed: String(data.signed_count) })}</p>
          {data.gates.length === 0 ? (
            <p>{t("gates.none")}</p>
          ) : (
            <table>
              <caption>{t("gates.caption")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("gates.col.id")}</th>
                  <th scope="col">{t("gates.col.decision")}</th>
                  <th scope="col">{t("gates.col.role")}</th>
                  <th scope="col">{t("gates.col.status")}</th>
                  <th scope="col">{t("gates.col.ready")}</th>
                  <th scope="col">{t("gates.col.held")}</th>
                </tr>
              </thead>
              <tbody>
                {data.gates.map((gate) => (
                  <tr key={gate.id}>
                    <th scope="row">{gate.id}</th>
                    <td>{gate.title}</td>
                    <td>{gate.accountable_role}</td>
                    <td>{statusText(gate.status)}</td>
                    <td>{gate.code_ready}</td>
                    <td>{gate.held}</td>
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
