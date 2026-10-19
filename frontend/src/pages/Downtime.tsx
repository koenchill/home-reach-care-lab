import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

export function Downtime() {
  const { client } = useSession();
  const [state, reload] = useLoad(() => client.downtime(), "downtime");
  return (
    <section aria-labelledby="dt-h">
      <h1 id="dt-h">{t("downtime.title")}</h1>
      <p>{t("downtime.help")}</p>
      {state.status === "loading" && <Loading />}
      {state.status === "error" && <ErrorNotice error={state.error} onRetry={reload} />}
      {state.status === "ok" && (
        <>
          <p>{t("downtime.generated", { at: formatDateTime(state.data.generated_at) })}</p>
          {state.data.rows.length === 0 ? <p>{t("downtime.empty")}</p> : <pre aria-label={t("downtime.title")}>{state.data.printable}</pre>}
          <button type="button" onClick={() => window.print()}>
            {t("downtime.print")}
          </button>
        </>
      )}
    </section>
  );
}
