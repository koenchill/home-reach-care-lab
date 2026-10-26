import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

function driftText(status: string): string {
  if (status === "insufficient_data") return t("mon.drift.insufficient_data");
  if (status === "assessed") return t("mon.drift.assessed");
  return t("mon.drift.other", { status });
}

function overallText(overall: string): string {
  if (overall === "unknown") return t("mon.overall.unknown");
  if (overall === "stable") return t("mon.overall.stable");
  if (overall === "watch") return t("mon.overall.watch");
  if (overall === "action") return t("mon.overall.action");
  return t("mon.overall.other", { overall });
}

/** Read-only. A drift breach does not pause display, and this page cannot approve a model. */
export function ModelMonitoring() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.modelMonitoring(), "model-monitoring");
  const data = page.status === "ok" ? page.data : null;
  const features = data ? Object.entries(data.drift.features) : [];

  return (
    <section aria-labelledby="mon-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="mon-h">{t("mon.title")}</h1>
      <p>{t("mon.help")}</p>
      {!online && <p role="status">{t("mon.offline")}</p>}
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {data && (
        <>
          <p>
            <button type="button" onClick={reload} disabled={!online}>
              {t("mon.refresh")}
            </button>
          </p>
          <p>{data.demo_only ? t("mon.demo") : t("mon.notDemo")}</p>
          <dl>
            <dt>{t("mon.version")}</dt>
            <dd>{data.model_version}</dd>
            <dt>{t("mon.approval")}</dt>
            <dd>{data.approval_status}</dd>
            <dt>{t("mon.display")}</dt>
            <dd>{data.display_mode}</dd>
            <dt>{t("mon.expires")}</dt>
            <dd>{formatDateTime(data.model_expires_at)}</dd>
          </dl>
          <p>{t("mon.windows", { baseline: data.windows.baseline_days, recent: data.windows.recent_days })}</p>
          <p>{t("mon.thresholds", { watch: data.thresholds.psi_watch, action: data.thresholds.psi_action, min: data.thresholds.min_window })}</p>
          <p>{driftText(data.drift.status)}</p>
          <p>{overallText(data.drift.overall)}</p>
          {data.drift.note && <p>{data.drift.note}</p>}
          {data.drift.recommendation && <p>{data.drift.recommendation}</p>}
          <h2>{t("mon.features")}</h2>
          {features.length === 0 ? (
            <p>{t("mon.noFeatures")}</p>
          ) : (
            <table>
              <caption>{t("mon.features")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("mon.col.feature")}</th>
                  <th scope="col">{t("mon.col.psi")}</th>
                  <th scope="col">{t("mon.col.level")}</th>
                </tr>
              </thead>
              <tbody>
                {features.map(([name, row]) => (
                  <tr key={name}>
                    <th scope="row">{name}</th>
                    <td>{row.psi}</td>
                    <td>{row.level}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <h2>{t("mon.score")}</h2>
          {data.drift.score ? (
            <p>
              {data.drift.score.psi} ({data.drift.score.level})
            </p>
          ) : (
            <p>{t("mon.noScore")}</p>
          )}
        </>
      )}
    </section>
  );
}
