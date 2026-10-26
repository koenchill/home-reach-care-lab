import { useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import type { ExperimentReport, ExperimentView } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

function when(iso: string | null): string {
  return iso ? formatDateTime(iso) : t("common.none");
}

function scoreText(visible: boolean): string {
  return visible ? t("exp.arm.scoreShown") : t("exp.arm.scoreHidden");
}

function progressText(progress: ExperimentReport["progress"]): string {
  const fields = { smallest: String(progress.smallest_arm), required: String(progress.required_per_arm) };
  if (progress.complete) return t("exp.progress.complete", fields);
  return t("exp.progress.open", fields);
}

function ratioText(status: string): string {
  if (status === "insufficient_data") return t("exp.ratio.insufficient");
  if (status === "mismatch") return t("exp.ratio.mismatch");
  if (status === "ok") return t("exp.ratio.ok");
  return t("exp.ratio.other", { status });
}

/** One experiment and, on request, its assignment and delivery counts. The page does not start, stop, assign, or log. */
export function ExperimentLookup() {
  const { client } = useSession();
  const online = useOnline();
  const [draft, setDraft] = useState("");
  const [asked, setAsked] = useState<string | null>(null);
  const [page, reload] = useLoad(async () => (asked ? client.experiment(asked) : null), asked ?? "");
  const [report, setReport] = useState<ExperimentReport | null>(null);
  const [reportFor, setReportFor] = useState<string | null>(null);
  const [reportError, setReportError] = useState<string | null>(null);
  const [reportBusy, setReportBusy] = useState(false);

  const experiment: ExperimentView | null = asked && page.status === "ok" ? page.data : null;
  const shown = experiment && report && reportFor === asked ? report : null;
  const ref = draft.trim();

  const lookUp = (e: FormEvent) => {
    e.preventDefault();
    if (!online || ref === "") return;
    setReport(null);
    setReportFor(null);
    setReportError(null);
    if (ref === asked) reload();
    else setAsked(ref);
  };

  async function loadReport() {
    if (!asked || !online || reportBusy) return;
    setReportBusy(true);
    setReportError(null);
    try {
      const fetched = await client.experimentReport(asked);
      setReport(fetched);
      setReportFor(asked);
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setReport(null);
      setReportError(t("exp.reportFailed", { message: api.message }));
    } finally {
      setReportBusy(false);
    }
  }

  const deliveries = shown
    ? Object.entries(shown.interventions_by_arm).flatMap(([arm, counts]) =>
        Object.entries(counts).map(([intervention, n]) => ({ arm, intervention, n })),
      )
    : [];
  const assigned = shown ? Object.entries(shown.assigned_by_arm) : [];

  return (
    <section aria-labelledby="exp-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="exp-h">{t("exp.title")}</h1>
      <p>{t("exp.help")}</p>
      {!online && <p role="status">{t("exp.offline")}</p>}
      <form onSubmit={lookUp}>
        <p>
          <label>
            {t("exp.id")} <input value={draft} onChange={(e) => setDraft(e.target.value)} maxLength={64} size={40} autoComplete="off" />
          </label>
        </p>
        <button type="submit" disabled={!online || ref === ""}>
          {t("exp.lookup")}
        </button>
      </form>
      {asked && page.status === "loading" && <Loading />}
      {asked && page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {experiment && (
        <>
          <h2>{experiment.title}</h2>
          <dl>
            <dt>{t("exp.status")}</dt>
            <dd>{experiment.status}</dd>
            <dt>{t("exp.required")}</dt>
            <dd>{experiment.required_per_arm}</dd>
            <dt>{t("exp.metric")}</dt>
            <dd>{experiment.primary_metric}</dd>
            <dt>{t("exp.holdout")}</dt>
            <dd>{experiment.holdout_fraction}</dd>
            <dt>{t("exp.started")}</dt>
            <dd>{when(experiment.started_at)}</dd>
            <dt>{t("exp.stopped")}</dt>
            <dd>{when(experiment.stopped_at)}</dd>
          </dl>
          <p>{experiment.approval_ref ? t("exp.approval", { ref: experiment.approval_ref }) : t("exp.noApproval")}</p>
          <h3>{t("exp.arms")}</h3>
          <ul>
            {experiment.arms.map((arm) => (
              <li key={arm.key}>
                {arm.key}: {scoreText(arm.score_visible)}
              </li>
            ))}
          </ul>
          <button type="button" onClick={() => void loadReport()} disabled={!online || reportBusy}>
            {t("exp.report")}
          </button>
        </>
      )}
      {reportError && <p role="alert">{reportError}</p>}
      {shown && (
        <>
          <p>{shown.note}</p>
          <p>{progressText(shown.progress)}</p>
          <p>{ratioText(shown.sample_ratio_check.status)}</p>
          <h3>{t("exp.assigned")}</h3>
          {assigned.length === 0 ? (
            <p>{t("exp.assigned.none")}</p>
          ) : (
            <table>
              <caption>{t("exp.assigned")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("exp.col.arm")}</th>
                  <th scope="col">{t("exp.col.count")}</th>
                </tr>
              </thead>
              <tbody>
                {assigned.map(([arm, n]) => (
                  <tr key={arm}>
                    <th scope="row">{arm}</th>
                    <td>{n}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <h3>{t("exp.deliveries")}</h3>
          {deliveries.length === 0 ? (
            <p>{t("exp.deliveries.none")}</p>
          ) : (
            <table>
              <caption>{t("exp.deliveries")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("exp.col.arm")}</th>
                  <th scope="col">{t("exp.col.intervention")}</th>
                  <th scope="col">{t("exp.col.count")}</th>
                </tr>
              </thead>
              <tbody>
                {deliveries.map((row) => (
                  <tr key={`${row.arm}:${row.intervention}`}>
                    <th scope="row">{row.arm}</th>
                    <td>{row.intervention}</td>
                    <td>{row.n}</td>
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
