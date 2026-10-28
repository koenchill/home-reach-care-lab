import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

function statusText(status: string): string {
  if (status === "open") return t("gates.status.open");
  return t("gates.status.other", { status });
}

/** Read-only list of the eight decisions to start. The page does not perform one. */
export function DecisionPackets() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.decisionPackets(), "decision-packets");
  const data = page.status === "ok" ? page.data : null;

  return (
    <section aria-labelledby="packets-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="packets-h">{t("packets.title")}</h1>
      <p>{t("packets.help")}</p>
      <p>
        <a href="#/human-gates">{t("nav.gates")}</a>
      </p>
      {!online && <p role="status">{t("packets.offline")}</p>}
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {data && (
        <>
          <p>
            <button type="button" onClick={reload} disabled={!online}>
              {t("packets.refresh")}
            </button>
          </p>
          <p>{t("packets.count", { open: String(data.open_count), signed: String(data.signed_count) })}</p>
          {data.packets.length === 0 ? (
            <p>{t("packets.none")}</p>
          ) : (
            <table>
              <caption>{t("packets.caption")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("packets.col.order")}</th>
                  <th scope="col">{t("packets.col.gates")}</th>
                  <th scope="col">{t("packets.col.who")}</th>
                  <th scope="col">{t("packets.col.status")}</th>
                  <th scope="col">{t("packets.col.action")}</th>
                  <th scope="col">{t("packets.col.written")}</th>
                  <th scope="col">{t("packets.col.held")}</th>
                </tr>
              </thead>
              <tbody>
                {data.packets.map((packet) => (
                  <tr key={packet.order}>
                    <th scope="row">{packet.order}</th>
                    <td>{packet.gates}</td>
                    <td>{packet.who}</td>
                    <td>{statusText(packet.status)}</td>
                    <td>{packet.action}</td>
                    <td>{packet.written}</td>
                    <td>{packet.held}</td>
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
