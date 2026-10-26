import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

/** Read-only daily counts. The page cannot know the caller's role from an opaque token, so it shows what the API returns and
 *  the API's refusal. It does not resolve an appointment or edit an event. */
export function Reconciliation() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.reconciliationReport(), "reconciliation");
  const report = page.status === "ok" ? page.data : null;

  return (
    <section aria-labelledby="recon-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="recon-h">{t("recon.title")}</h1>
      <p>{t("recon.help")}</p>
      {!online && <p role="status">{t("recon.offline")}</p>}
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {report && (
        <>
          <p>
            <button type="button" onClick={reload} disabled={!online}>
              {t("recon.refresh")}
            </button>
          </p>
          <p>{t("recon.asOf", { at: formatDateTime(report.as_of) })}</p>
          {report.note && <p>{report.note}</p>}

          <h2>{t("recon.inbound")}</h2>
          <p>{t("recon.denominator", { count: report.inbound_denominator })}</p>
          <Counts caption={t("recon.inbound")} counts={report.inbound_events_by_status} nameHeader="status" />

          <h2>{t("recon.discrepancies")}</h2>
          <Refs title={t("recon.missingLocal")} refs={report.referral_discrepancies.created_at_source_missing_locally} />
          <Refs title={t("recon.localOnly")} refs={report.referral_discrepancies.local_without_source_event} />

          <h2>{t("recon.outbox")}</h2>
          <p>{t("recon.dead", { count: report.dead_letter_count })}</p>
          <Counts caption={t("recon.outbox")} counts={report.outbox_by_status} nameHeader="status" />

          <h2>{t("recon.appointments")}</h2>
          <Counts caption={t("recon.appointments")} counts={report.appointments_by_state} nameHeader="state" />

          <h2>{t("recon.unresolved")}</h2>
          <p className="hint">{t("recon.unresolved.help")}</p>
          {report.unresolved.length === 0 ? (
            <p>{t("recon.unresolved.none")}</p>
          ) : (
            <table>
              <caption>{t("recon.unresolved.caption")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("recon.col.appointment")}</th>
                  <th scope="col">{t("recon.col.age")}</th>
                  <th scope="col">{t("recon.col.sla")}</th>
                  <th scope="col">{t("recon.col.finding")}</th>
                </tr>
              </thead>
              <tbody>
                {report.unresolved.map((row) => (
                  <tr key={row.appointment_id}>
                    <th scope="row">{row.appointment_id}</th>
                    <td>{row.age_hours}</td>
                    <td>{row.sla_breached ? t("recon.yes") : t("recon.no")}</td>
                    <td>{row.latest_finding ?? t("common.none")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          <h2>{t("recon.identity")}</h2>
          <p>
            {t("recon.identity.pending", { count: report.identity_reviews_pending })}{" "}
            <a href="#/identity-reviews">{t("recon.identity.link")}</a>
          </p>
        </>
      )}
    </section>
  );
}

function Counts({ caption, counts, nameHeader }: { caption: string; counts: Record<string, number>; nameHeader: "status" | "state" }) {
  const rows = Object.entries(counts).sort(([a], [b]) => a.localeCompare(b));
  if (rows.length === 0) return <p>{t("common.none")}</p>;
  return (
    <table>
      <caption>{caption}</caption>
      <thead>
        <tr>
          <th scope="col">{nameHeader === "status" ? t("recon.col.status") : t("recon.col.state")}</th>
          <th scope="col">{t("recon.col.count")}</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(([name, count]) => (
          <tr key={name}>
            <th scope="row">{name}</th>
            <td>{count}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Refs({ title, refs }: { title: string; refs: string[] }) {
  return (
    <>
      <h3>{title}</h3>
      {refs.length === 0 ? (
        <p>{t("common.none")}</p>
      ) : (
        <ul>
          {refs.map((ref) => (
            <li key={ref}>{ref}</li>
          ))}
        </ul>
      )}
    </>
  );
}
