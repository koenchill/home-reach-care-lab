import type { AccessMatrix, AccessRule } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { list } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

function yesNo(value: boolean): string {
  return value ? t("matrix.yes") : t("matrix.no");
}

function notesText(rule: AccessRule): string {
  return rule.notes.trim() === "" ? t("common.none") : rule.notes;
}

/** The authorization rules. Read only. The page cannot know the caller's role, so a refusal is the service's answer. */
export function AccessMatrixPage() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.accessMatrix(), "access-matrix");
  const matrix: AccessMatrix | null = page.status === "ok" ? page.data : null;

  return (
    <section aria-labelledby="matrix-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="matrix-h">{t("matrix.title")}</h1>
      <p>{t("matrix.help")}</p>
      {!online && <p role="status">{t("matrix.offline")}</p>}
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {matrix && <p>{matrix.default === "deny" ? t("matrix.default") : t("matrix.defaultOther", { value: matrix.default })}</p>}
      {matrix && matrix.rules.length === 0 && <p>{t("matrix.empty")}</p>}
      {matrix && matrix.rules.length > 0 && (
        <table>
          <caption>{t("matrix.caption")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("matrix.col.action")}</th>
              <th scope="col">{t("matrix.col.roles")}</th>
              <th scope="col">{t("matrix.col.purposes")}</th>
              <th scope="col">{t("matrix.col.data")}</th>
              <th scope="col">{t("matrix.col.assignment")}</th>
              <th scope="col">{t("matrix.col.machine")}</th>
              <th scope="col">{t("matrix.col.emergency")}</th>
              <th scope="col">{t("matrix.col.notes")}</th>
            </tr>
          </thead>
          <tbody>
            {matrix.rules.map((rule) => (
              <tr key={rule.action}>
                <th scope="row">{rule.action}</th>
                <td>{list(rule.roles)}</td>
                <td>{list(rule.purposes)}</td>
                <td>{rule.data_class}</td>
                <td>{yesNo(rule.require_assignment)}</td>
                <td>{yesNo(rule.machine_only)}</td>
                <td>{yesNo(rule.emergency_ok)}</td>
                <td>{notesText(rule)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {matrix && (
        <button type="button" onClick={reload} disabled={!online}>
          {t("common.retry")}
        </button>
      )}
    </section>
  );
}
