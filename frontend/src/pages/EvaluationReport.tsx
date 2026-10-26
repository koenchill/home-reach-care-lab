import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

/** Read-only summary of the evaluation file. Subgroup tables stay in the file and are not rendered. */
export function EvaluationReport() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.evaluation(), "evaluation");
  const data = page.status === "ok" ? page.data : null;
  const limitations = data?.limitations ?? [];

  return (
    <section aria-labelledby="eval-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="eval-h">{t("eval.title")}</h1>
      <p>{t("eval.help")}</p>
      {!online && <p role="status">{t("eval.offline")}</p>}
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {data && (
        <>
          <p>
            <button type="button" onClick={reload} disabled={!online}>
              {t("eval.refresh")}
            </button>
          </p>
          <p>{data.synthetic === true ? t("eval.synthetic") : t("eval.notSynthetic")}</p>
          <h2>{t("eval.summary")}</h2>
          <p>{data.plain_language ? data.plain_language : t("eval.noSummary")}</p>
          <h2>{t("eval.limitations")}</h2>
          {limitations.length === 0 ? (
            <p>{t("eval.noLimitations")}</p>
          ) : (
            <ul>
              {limitations.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          )}
          {data.schema && (
            <p>
              {t("eval.schema")}: {data.schema}
            </p>
          )}
        </>
      )}
    </section>
  );
}
