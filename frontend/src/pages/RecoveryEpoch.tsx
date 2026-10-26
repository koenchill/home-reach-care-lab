import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

/** Read-only. Advancing the epoch ends older job claims and is not offered here. */
export function RecoveryEpoch() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.recoveryEpoch(), "recovery-epoch");
  const data = page.status === "ok" ? page.data : null;

  return (
    <section aria-labelledby="epoch-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="epoch-h">{t("epoch.title")}</h1>
      <p>{t("epoch.help")}</p>
      {!online && <p role="status">{t("epoch.offline")}</p>}
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {data && (
        <>
          <p>
            <button type="button" onClick={reload} disabled={!online}>
              {t("epoch.refresh")}
            </button>
          </p>
          <p>{data.behind ? t("epoch.behind") : t("epoch.current")}</p>
          <dl>
            <dt>{t("epoch.effective")}</dt>
            <dd>{data.epoch}</dd>
            <dt>{t("epoch.stored")}</dt>
            <dd>{data.stored}</dd>
            <dt>{t("epoch.floor")}</dt>
            <dd>{data.configured_floor}</dd>
          </dl>
        </>
      )}
    </section>
  );
}
