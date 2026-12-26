import { useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import type { AppointmentView, OutcomeIn, OutcomeView, ResolveIn } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

/** Daily counts, plus a resolution for one unresolved appointment. The page cannot know the caller's role from an opaque
 *  token, so it shows what the API returns and the API's refusal. It does not edit an event. */
export function Reconciliation() {
  const { client } = useSession();
  const online = useOnline();
  const [page, reload] = useLoad(() => client.reconciliationReport(), "reconciliation");
  const [recorded, setRecorded] = useState<string | null>(null);
  const report = page.status === "ok" ? page.data : null;

  return (
    <section aria-labelledby="recon-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="recon-h">{t("recon.title")}</h1>
      <p>{t("recon.help")}</p>
      {!online && <p role="status">{t("recon.offline")}</p>}
      {recorded && <p role="status">{recorded}</p>}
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

          <h2>{t("recon.held")}</h2>
          <p className="hint">{t("recon.held.help")}</p>
          {report.awaiting_source_release.length === 0 ? (
            <p>{t("recon.held.none")}</p>
          ) : (
            <table>
              <caption>{t("recon.held")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("recon.col.appointment")}</th>
                  <th scope="col">{t("recon.col.start")}</th>
                  <th scope="col">{t("recon.col.state")}</th>
                  <th scope="col">{t("recon.col.person")}</th>
                  <th scope="col">{t("recon.col.finding")}</th>
                </tr>
              </thead>
              <tbody>
                {report.awaiting_source_release.map((row) => (
                  <tr key={row.appointment_id}>
                    <th scope="row">{row.appointment_id}</th>
                    <td>{formatDateTime(row.start)}</td>
                    <td>{row.state}</td>
                    <td>{row.needs_person ? t("recon.yes") : t("recon.no")}</td>
                    <td>{row.latest_finding ?? t("common.none")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          <ResolveAppointment
            online={online}
            onResolved={(message) => {
              setRecorded(message);
              reload();
            }}
          />

          <RecordOutcome
            online={online}
            onRecorded={(message) => {
              setRecorded(message);
              reload();
            }}
          />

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

function ResolveAppointment({ online, onResolved }: { online: boolean; onResolved: (message: string) => void }) {
  const { client } = useSession();
  const [appointmentId, setAppointmentId] = useState("");
  const [loaded, setLoaded] = useState<AppointmentView | null>(null);
  const [resolution, setResolution] = useState("");
  const [resolutionRef, setResolutionRef] = useState("");
  const [rationale, setRationale] = useState("");
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = loaded !== null && (resolution === "confirm" || resolution === "cancel") && resolutionRef.trim() !== "" && rationale.trim() !== "";

  const lookup = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || appointmentId.trim() === "") return;
    setBusy(true);
    setFailure(null);
    setLoaded(null);
    try {
      setLoaded(await client.appointment(appointmentId.trim()));
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("recon.resolve.lookupFailed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || loaded === null) return;
    setBusy(true);
    setFailure(null);
    const body: ResolveIn = {
      resolution,
      resolution_ref: resolutionRef.trim(),
      rationale: rationale.trim(),
      expected_version: loaded.version,
    };
    try {
      const result = await client.resolveAppointment(loaded.id, body);
      setLoaded(null);
      setAppointmentId("");
      setResolution("");
      setResolutionRef("");
      setRationale("");
      onResolved(t("recon.resolve.recorded", { message: result.message }));
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("recon.resolve.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("recon.resolve.title")}</h2>
      <p>{t("recon.resolve.help")}</p>
      {!online && <p role="status">{t("recon.resolve.offline")}</p>}
      {failure && <p role="alert">{failure}</p>}
      {loaded && <p role="status">{t("recon.resolve.loaded", { id: loaded.id, version: loaded.version, state: loaded.state })}</p>}
      <form onSubmit={(e) => void lookup(e)}>
        <p>
          <label>
            {t("recon.resolve.id")} <input value={appointmentId} onChange={(e) => setAppointmentId(e.target.value)} size={40} autoComplete="off" />
          </label>
        </p>
        <button type="submit" disabled={!online || busy || appointmentId.trim() === ""}>
          {t("recon.resolve.lookup")}
        </button>
      </form>
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("recon.resolve.title")}</legend>
          <p>
            <label>
              {t("recon.resolve.choice")}{" "}
              <select value={resolution} onChange={(e) => setResolution(e.target.value)}>
                <option value="">{t("recon.resolve.choose")}</option>
                <option value="confirm">{t("recon.resolve.confirm")}</option>
                <option value="cancel">{t("recon.resolve.cancel")}</option>
              </select>
            </label>
          </p>
          <p>
            <label>
              {t("recon.resolve.ref")} <input value={resolutionRef} onChange={(e) => setResolutionRef(e.target.value)} maxLength={128} size={40} autoComplete="off" />
            </label>
          </p>
          <p>
            <label>
              {t("recon.resolve.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("recon.resolve.submit")}
          </button>
        </fieldset>
      </form>
    </>
  );
}

function RecordOutcome({ online, onRecorded }: { online: boolean; onRecorded: (message: string) => void }) {
  const { client } = useSession();
  const [appointmentId, setAppointmentId] = useState("");
  const [loaded, setLoaded] = useState<OutcomeView | null>(null);
  const [command, setCommand] = useState("");
  const [encounter, setEncounter] = useState("");
  const [evidence, setEvidence] = useState("");
  const [sourceRef, setSourceRef] = useState("");
  const [cause, setCause] = useState("");
  const [rationale, setRationale] = useState("");
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const completed = command === "reconcile_completed";
  const noncompletion = command === "reconcile_patient_noncompletion" || command === "reconcile_operational_noncompletion";
  const fieldsReady = completed
    ? encounter.trim() !== "" && evidence.trim() !== ""
    : noncompletion && sourceRef.trim() !== "" && cause.trim() !== "";
  const ready = loaded !== null && fieldsReady && rationale.trim() !== "";

  const lookup = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || appointmentId.trim() === "") return;
    setBusy(true);
    setFailure(null);
    setLoaded(null);
    try {
      setLoaded(await client.appointmentOutcome(appointmentId.trim()));
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("recon.outcome.lookupFailed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || loaded === null) return;
    setBusy(true);
    setFailure(null);
    const body: OutcomeIn = {
      command,
      rationale: rationale.trim(),
      expected_version: loaded.version,
      encounter_reference: completed ? encounter.trim() : null,
      authenticated_evidence: completed ? evidence.trim() : null,
      source_ref: noncompletion ? sourceRef.trim() : null,
      cause: noncompletion ? cause.trim() : null,
    };
    try {
      const result = await client.recordOutcome(loaded.appointment_id, body);
      setLoaded(null);
      setAppointmentId("");
      setCommand("");
      setEncounter("");
      setEvidence("");
      setSourceRef("");
      setCause("");
      setRationale("");
      onRecorded(t("recon.outcome.recorded", { state: result.state }));
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("recon.outcome.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h2>{t("recon.outcome.title")}</h2>
      <p>{t("recon.outcome.help")}</p>
      {!online && <p role="status">{t("recon.outcome.offline")}</p>}
      {failure && <p role="alert">{failure}</p>}
      {loaded && <p role="status">{t("recon.outcome.loaded", { id: loaded.appointment_id, state: loaded.state, version: loaded.version })}</p>}
      <form onSubmit={(e) => void lookup(e)}>
        <p>
          <label>
            {t("recon.outcome.id")} <input value={appointmentId} onChange={(e) => setAppointmentId(e.target.value)} size={40} autoComplete="off" />
          </label>
        </p>
        <button type="submit" disabled={!online || busy || appointmentId.trim() === ""}>
          {t("recon.outcome.lookup")}
        </button>
      </form>
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("recon.outcome.title")}</legend>
          <p>
            <label>
              {t("recon.outcome.command")}{" "}
              <select value={command} onChange={(e) => setCommand(e.target.value)}>
                <option value="">{t("recon.outcome.choose")}</option>
                <option value="reconcile_completed">{t("recon.outcome.completed")}</option>
                <option value="reconcile_patient_noncompletion">{t("recon.outcome.patient")}</option>
                <option value="reconcile_operational_noncompletion">{t("recon.outcome.operational")}</option>
              </select>
            </label>
          </p>
          {completed && (
            <>
              <p>
                <label>
                  {t("recon.outcome.encounter")} <input value={encounter} onChange={(e) => setEncounter(e.target.value)} maxLength={128} size={40} autoComplete="off" />
                </label>
              </p>
              <p>
                <label>
                  {t("recon.outcome.evidence")} <input value={evidence} onChange={(e) => setEvidence(e.target.value)} maxLength={128} size={40} autoComplete="off" />
                </label>
              </p>
            </>
          )}
          {noncompletion && (
            <>
              <p>
                <label>
                  {t("recon.outcome.source")} <input value={sourceRef} onChange={(e) => setSourceRef(e.target.value)} maxLength={128} size={40} autoComplete="off" />
                </label>
              </p>
              <p>
                <label>
                  {t("recon.outcome.cause")} <input value={cause} onChange={(e) => setCause(e.target.value)} maxLength={500} size={60} />
                </label>
              </p>
            </>
          )}
          <p>
            <label>
              {t("recon.outcome.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("recon.outcome.submit")}
          </button>
        </fieldset>
      </form>
    </>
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
