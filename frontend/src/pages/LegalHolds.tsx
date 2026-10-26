import { useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import type { LegalHold, LegalHoldPage } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

/** Opaque case or ticket id, the same pattern the API requires. Not a name. */
const REF = /^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$/;
type ScopeKind = "tenant" | "patient" | "referral";

interface More {
  base: string;
  rows: LegalHold[];
  next: string | null;
  failed: boolean;
  busy: boolean;
}

function scopeText(h: LegalHold): string {
  if (h.scope_kind === "tenant") return t("legal.scope.tenant");
  const ref = h.scope_ref ?? t("common.none");
  if (h.scope_kind === "patient") return t("legal.scope.patient", { ref });
  if (h.scope_kind === "referral") return t("legal.scope.referral", { ref });
  return t("legal.scope.other", { kind: h.scope_kind, ref });
}

/** Legal holds for a privacy officer. The page cannot know the caller's role, so it shows the API's list and the API's refusal.
 *  The rationale is sent once and is not in the list the API returns. */
export function LegalHolds() {
  const { client } = useSession();
  const online = useOnline();
  const [activeOnly, setActiveOnly] = useState(true);
  const [page, reload] = useLoad(() => client.legalHolds(undefined, activeOnly), `legal-holds-${activeOnly}`);
  const [more, setMore] = useState<More | null>(null);
  const [releasing, setReleasing] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const first = page.status === "ok" ? page.data : null;
  const base = `${activeOnly}:${first ? first.items.map((h) => h.id).join(",") : ""}`;
  const extra = first && more && more.base === base ? more : null;
  const items = first ? [...first.items, ...(extra?.rows ?? [])] : [];
  const next = first ? (extra ? extra.next : first.next_cursor) : null;

  async function showMore() {
    if (!first || !next) return;
    const prior = extra ?? { base, rows: [], next, failed: false, busy: false };
    setMore({ ...prior, failed: false, busy: true });
    try {
      const fetched: LegalHoldPage = await client.legalHolds(next, activeOnly);
      const seen = new Set([...first.items, ...prior.rows].map((h) => h.id));
      setMore({ base, rows: [...prior.rows, ...fetched.items.filter((h) => !seen.has(h.id))], next: fetched.next_cursor, failed: false, busy: false });
    } catch {
      setMore({ ...prior, failed: true, busy: false });
    }
  }

  const run = async (action: () => Promise<string>) => {
    if (busy) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    try {
      setNotice(await action());
      setReleasing(null);
      setMore(null);
      reload();
    } catch (e) {
      const err = e instanceof ApiError ? e : new ApiError("unknown_error", String(e), 0, "");
      setFailure(t("legal.failed", { message: err.message }));
    } finally {
      setBusy(false);
    }
  };

  const disabled = !online || busy;

  return (
    <section aria-labelledby="legal-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="legal-h">{t("legal.title")}</h1>
      <p>{t("legal.help")}</p>
      {!online && <p role="status">{t("legal.offline")}</p>}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      <p>
        <label>
          <input type="checkbox" checked={!activeOnly} onChange={(e) => { setActiveOnly(!e.target.checked); setMore(null); }} /> {t("legal.includeReleased")}
        </label>
      </p>
      {page.status === "loading" && <Loading />}
      {page.status === "error" && <ErrorNotice error={page.error} onRetry={reload} />}
      {page.status === "ok" && (
        <>
          {items.length === 0 ? (
            <p>{activeOnly ? t("legal.none") : t("legal.noneReleased")}</p>
          ) : (
            <table>
              <caption>{t("legal.caption")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("legal.col.scope")}</th>
                  <th scope="col">{t("legal.col.matter")}</th>
                  <th scope="col">{t("legal.col.placed")}</th>
                  <th scope="col">{t("legal.col.status")}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((h) => (
                  <tr key={h.id}>
                    <th scope="row">{scopeText(h)}</th>
                    <td>{h.matter_ref}</td>
                    <td>{t("legal.placed", { by: h.placed_by, at: formatDateTime(h.placed_at) })}</td>
                    <td>
                      {h.active ? (
                        <>
                          <span>{t("legal.active")}</span>{" "}
                          <button type="button" disabled={disabled} onClick={() => setReleasing(h.id)}>
                            {t("legal.release", { id: h.id })}
                          </button>
                        </>
                      ) : (
                        <span>{t("legal.released", { by: h.released_by ?? t("common.none"), at: h.released_at ? formatDateTime(h.released_at) : t("common.none"), ref: h.release_ref ?? t("common.none") })}</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {extra?.failed && <p role="alert">{t("legal.moreFailed")}</p>}
          {next && (
            <p>
              <button type="button" disabled={extra?.busy} onClick={() => void showMore()}>
                {t("legal.more")}
              </button>
            </p>
          )}
          {releasing && (
            <ReleaseForm
              key={releasing}
              id={releasing}
              disabled={disabled}
              onCancel={() => setReleasing(null)}
              onSubmit={(release_ref, rationale) =>
                run(() => client.releaseLegalHold(releasing, { release_ref, rationale }).then(() => t("legal.releasedNotice", { id: releasing })))
              }
            />
          )}
          <PlaceForm
            disabled={disabled}
            onSubmit={(body) => run(() => client.placeLegalHold(body).then((h) => t("legal.placedNotice", { id: h.id })))}
          />
        </>
      )}
    </section>
  );
}

function PlaceForm(p: { disabled: boolean; onSubmit: (body: { scope_kind: ScopeKind; scope_ref: string | null; matter_ref: string; rationale: string }) => Promise<void> }) {
  const [scope, setScope] = useState<ScopeKind>("tenant");
  const [scopeRef, setScopeRef] = useState("");
  const [matter, setMatter] = useState("");
  const [rationale, setRationale] = useState("");
  const [badRef, setBadRef] = useState(false);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const why = rationale.trim();
    const matterRef = matter.trim();
    const ref = scope === "tenant" ? null : scopeRef.trim();
    if (!why || !REF.test(matterRef) || (ref !== null && !REF.test(ref))) {
      setBadRef(!REF.test(matterRef) || (ref !== null && !REF.test(ref)));
      return;
    }
    setBadRef(false);
    void p.onSubmit({ scope_kind: scope, scope_ref: ref, matter_ref: matterRef, rationale: why });
  };
  const ready = rationale.trim() !== "" && REF.test(matter.trim()) && (scope === "tenant" || REF.test(scopeRef.trim()));
  return (
    <form onSubmit={submit}>
      <fieldset>
        <legend>{t("legal.place.legend")}</legend>
        <label>
          {t("legal.place.scope")}{" "}
          <select value={scope} onChange={(e) => setScope(e.target.value as ScopeKind)}>
            <option value="tenant">{t("legal.place.tenant")}</option>
            <option value="patient">{t("legal.place.patient")}</option>
            <option value="referral">{t("legal.place.referral")}</option>
          </select>
        </label>
        {scope !== "tenant" && (
          <p>
            <label>
              {t("legal.place.scopeRef")} <input value={scopeRef} onChange={(e) => setScopeRef(e.target.value)} maxLength={64} />
            </label>
          </p>
        )}
        <p>
          <label>
            {t("legal.place.matter")} <input value={matter} onChange={(e) => setMatter(e.target.value)} maxLength={64} />
          </label>
        </p>
        <p>
          <label>
            {t("legal.place.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
          </label>
        </p>
        {badRef && <p role="alert">{t("legal.refInvalid")}</p>}
        <button type="submit" disabled={p.disabled || !ready}>
          {t("legal.place.submit")}
        </button>
      </fieldset>
    </form>
  );
}

function ReleaseForm(p: { id: string; disabled: boolean; onSubmit: (ref: string, rationale: string) => Promise<void>; onCancel: () => void }) {
  const [ref, setRef] = useState("");
  const [rationale, setRationale] = useState("");
  const [badRef, setBadRef] = useState(false);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const why = rationale.trim();
    const release = ref.trim();
    if (!why || !REF.test(release)) {
      setBadRef(!REF.test(release));
      return;
    }
    setBadRef(false);
    void p.onSubmit(release, why);
  };
  return (
    <form onSubmit={submit}>
      <fieldset>
        <legend>{t("legal.release.legend", { id: p.id })}</legend>
        <p>
          <label>
            {t("legal.release.ref")} <input value={ref} onChange={(e) => setRef(e.target.value)} maxLength={64} />
          </label>
        </p>
        <p>
          <label>
            {t("legal.release.rationale")} <input value={rationale} onChange={(e) => setRationale(e.target.value)} maxLength={500} size={60} />
          </label>
        </p>
        {badRef && <p role="alert">{t("legal.refInvalid")}</p>}
        <button type="submit" disabled={p.disabled || rationale.trim() === "" || !REF.test(ref.trim())}>
          {t("legal.release.submit")}
        </button>{" "}
        <button type="button" onClick={p.onCancel}>
          {t("common.cancel")}
        </button>
      </fieldset>
    </form>
  );
}
