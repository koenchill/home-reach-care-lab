import { useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import type { CompleteVisitIn } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

/** Looks up one appointment and records authenticated documentation. This does not close the referral. */
export function CompleteVisit() {
  const { client } = useSession();
  const online = useOnline();
  const [draft, setDraft] = useState("");
  const [asked, setAsked] = useState<string | null>(null);
  const [page, reload] = useLoad(async () => (asked ? client.appointment(asked) : null), asked ?? "");
  const [encounter, setEncounter] = useState("");
  const [evidence, setEvidence] = useState("");
  const [rationale, setRationale] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const version = page.status === "ok" && page.data ? page.data.version : null;
  const ready = version !== null && encounter.trim() !== "" && evidence.trim() !== "" && rationale.trim() !== "";

  const lookup = (e: FormEvent) => {
    e.preventDefault();
    const id = draft.trim();
    if (!online || id === "") return;
    setNotice(null);
    setFailure(null);
    if (id === asked) reload();
    else setAsked(id);
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !ready || version === null || !asked) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    const body: CompleteVisitIn = {
      encounter_reference: encounter.trim(),
      authenticated_evidence: evidence.trim(),
      rationale: rationale.trim(),
      expected_version: version,
    };
    try {
      await client.completeVisit(asked, body);
      setNotice(t("complete.recorded"));
      setEncounter("");
      setEvidence("");
      setRationale("");
      reload();
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("complete.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="complete-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="complete-h">{t("complete.title")}</h1>
      <p>{t("complete.help")}</p>
      {!online && <p role="status">{t("complete.offline")}</p>}
      <form onSubmit={lookup}>
        <p>
          <label>
            {t("complete.lookup")} <input value={draft} onChange={(e) => setDraft(e.target.value)} size={24} />
          </label>
        </p>
        <button type="submit" disabled={!online || draft.trim() === ""}>
          {t("complete.show")}
        </button>
      </form>
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {page.status === "ok" && page.data && (
        <p>{t("complete.state", { state: page.data.state, version: page.data.version, referral: page.data.referral_id })}</p>
      )}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("complete.title")}</legend>
          <p>
            <label>
              {t("complete.encounter")}{" "}
              <input value={encounter} onChange={(e) => setEncounter(e.target.value)} maxLength={128} size={40} />
            </label>
          </p>
          <p>
            <label>
              {t("complete.evidence")}{" "}
              <input value={evidence} onChange={(e) => setEvidence(e.target.value)} maxLength={128} size={40} />
            </label>
          </p>
          <p>
            <label>
              {t("complete.rationale")}{" "}
              <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || !ready}>
            {t("complete.submit")}
          </button>
        </fieldset>
      </form>
    </section>
  );
}
