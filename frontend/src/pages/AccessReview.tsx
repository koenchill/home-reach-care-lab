import { useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import type { AccessPrincipal, AccessReport, BreakGlassGrant } from "../api/types";
import { ErrorNotice, Loading } from "../components/ErrorNotice";
import { formatDateTime, list } from "../components/format";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";

const when = (iso: string | null): string => (iso ? formatDateTime(iso) : t("common.none"));

function principalStatus(p: AccessPrincipal): string {
  if (p.suspended && p.restore_requested_by) return t("access.status.restorePending", { by: p.restore_requested_by });
  if (p.suspended && p.suspension_confirmation === "pending") return t("access.status.suspendedPending", { by: when(p.suspension_confirm_by) });
  if (p.suspended && p.suspension_confirmation === "overdue") return t("access.status.suspendedOverdue", { by: when(p.suspension_confirm_by) });
  if (p.suspended && p.suspension_confirmation === "confirmed") {
    return t("access.status.suspendedConfirmed", { by: p.suspension_confirmed_by ?? t("common.none") });
  }
  if (p.suspended) return t("access.status.suspended");
  if (p.dormant) return t("access.status.dormant");
  return t("access.status.active");
}

function reviewText(g: BreakGlassGrant): string {
  const r = g.review;
  if (r.status === "reviewed") {
    const outcome = r.outcome === "inappropriate" ? t("access.review.inappropriate") : t("access.review.appropriate");
    return t("access.review.reviewed", { outcome, by: r.by ?? t("common.none") });
  }
  return t("access.review.status", { status: r.status, due: when(r.due_at) });
}

/** Periodic access review (ID-4): who was seen, who is suspended, every emergency access with its uses, and the sign-off.
 *  The page cannot know the caller's role from an opaque token, so it simply shows what the API returns and the API's refusal. */
export function AccessReview() {
  const { client } = useSession();
  const online = useOnline();
  const [draftDays, setDraftDays] = useState("90");
  const [days, setDays] = useState(90);
  const [report, reload] = useLoad(() => client.accessReport(days), `access-report:${days}`);
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [suspending, setSuspending] = useState<string | null>(null);
  const [reviewing, setReviewing] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [countersigning, setCountersigning] = useState(false);
  const [busy, setBusy] = useState(false);

  const run = async (action: () => Promise<string>) => {
    if (busy) return;
    setBusy(true);
    setNotice(null);
    setFailure(null);
    try {
      setNotice(await action());
      setSuspending(null);
      setReviewing(null);
      setConfirming(null);
      setCountersigning(false);
      reload();
    } catch (e) {
      const err = e instanceof ApiError ? e : new ApiError("unknown_error", String(e), 0, "");
      setFailure(t("access.failed", { message: err.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="access-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="access-h">{t("access.title")}</h1>
      <p>{t("access.help")}</p>
      <p>{t("access.windowHelp")}</p>
      {!online && <p role="status">{t("access.offline")}</p>}
      <form
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          const n = /^\d+$/.test(draftDays.trim()) ? Number(draftDays) : NaN;
          if (!online || !Number.isInteger(n) || n < 1 || n > 366) return;
          if (n === days) reload();
          else setDays(n);
        }}
      >
        <p>
          <label>
            {t("access.days")}{" "}
            <input value={draftDays} onChange={(e) => setDraftDays(e.target.value)} inputMode="numeric" size={6} />
          </label>
        </p>
        <button type="submit" disabled={!online || !/^\d+$/.test(draftDays.trim()) || Number(draftDays) < 1 || Number(draftDays) > 366}>
          {t("access.showWindow")}
        </button>
      </form>
      {report.status === "ok" && (
        <p>
          <button
            type="button"
            onClick={() => {
              const blob = new Blob([JSON.stringify(report.data, null, 2)], { type: "application/json" });
              const url = URL.createObjectURL(blob);
              const a = document.createElement("a");
              a.href = url;
              a.download = `access-review-${report.data.window_days}d.json`;
              a.click();
              URL.revokeObjectURL(url);
            }}
          >
            {t("access.download")}
          </button>
        </p>
      )}
      {notice && <p role="status">{notice}</p>}
      {failure && <p role="alert">{failure}</p>}
      {report.status === "loading" && <Loading />}
      {report.status === "error" && <ErrorNotice error={report.error} onRetry={reload} />}
      {report.status === "ok" && (
        <Report
          data={report.data}
          disabled={!online || busy}
          suspending={suspending}
          reviewing={reviewing}
          confirming={confirming}
          countersigning={countersigning}
          onStartSuspend={(s) => {
            setSuspending(s);
            setReviewing(null);
            setConfirming(null);
          }}
          onStartReview={(id) => {
            setReviewing(id);
            setSuspending(null);
            setConfirming(null);
          }}
          onStartConfirm={(s) => {
            setConfirming(s);
            setSuspending(null);
            setReviewing(null);
          }}
          onStartCountersign={() => setCountersigning(true)}
          onCancel={() => {
            setSuspending(null);
            setReviewing(null);
            setConfirming(null);
            setCountersigning(false);
          }}
          onConfirmSuspension={(subject) => run(() => client.confirmSuspension(subject).then(() => t("access.confirmed", { subject })))}
          onCountersign={(id, comment) => run(() => client.countersign(id, report.data.digest, comment).then(() => t("access.countersigned")))}
          onWithdrawAttestation={(id) => run(() => client.withdrawAttestation(id).then(() => t("access.attest.withdrawn")))}
          onSuspend={(subject, reason) => run(() => client.suspend(subject, reason).then(() => t("access.suspended", { subject })))}
          onRestore={(subject) => run(() => client.restore(subject).then(() => t("access.restoreAsked", { subject })))}
          onApproveRestore={(subject) => run(() => client.approveRestore(subject).then(() => t("access.restored", { subject })))}
          onCancelRestore={(subject) => run(() => client.cancelRestore(subject).then(() => t("access.restoreCancelled", { subject })))}
          onEnd={(id) => run(() => client.endBreakGlass(id).then(() => t("access.ended", { id })))}
          onReview={(id, outcome, comment) => run(() => client.reviewBreakGlass(id, { outcome, comment }).then(() => t("access.reviewed", { id })))}
          onAttest={(comment) => run(() => client.attest(report.data.digest, comment).then((a) => t("access.attested", { id: a.id })))}
        />
      )}
    </section>
  );
}

interface ReportProps {
  data: AccessReport;
  disabled: boolean;
  suspending: string | null;
  reviewing: string | null;
  confirming: string | null;
  countersigning: boolean;
  onStartSuspend: (subject: string) => void;
  onStartReview: (id: string) => void;
  onStartConfirm: (subject: string) => void;
  onStartCountersign: () => void;
  onConfirmSuspension: (subject: string) => Promise<void>;
  onCountersign: (id: string, comment: string) => Promise<void>;
  onWithdrawAttestation: (id: string) => Promise<void>;
  onCancel: () => void;
  onSuspend: (subject: string, reason: string) => Promise<void>;
  onRestore: (subject: string) => Promise<void>;
  onApproveRestore: (subject: string) => Promise<void>;
  onCancelRestore: (subject: string) => Promise<void>;
  onEnd: (id: string) => Promise<void>;
  onReview: (id: string, outcome: "appropriate" | "inappropriate", comment: string) => Promise<void>;
  onAttest: (comment: string) => Promise<void>;
}

function Report(p: ReportProps) {
  const { data } = p;
  const tot = data.totals;
  return (
    <>
      <h2>{t("access.totals")}</h2>
      <p>
        {t("access.totals.line", {
          subjects: tot.subjects, privileged: tot.privileged, dormant: tot.dormant, suspended: tot.suspended,
          grants: tot.break_glass_grants, days: data.window_days, uses: tot.break_glass_uses, pending: tot.reviews_pending,
          overdue: tot.reviews_overdue, inappropriate: tot.reviews_inappropriate,
        })}
      </p>
      <p className="hint">{t("access.asOf", { at: formatDateTime(data.as_of) })}</p>

      <h2>{t("access.people")}</h2>
      <table>
        <caption>{t("access.people")}</caption>
        <thead>
          <tr>
            <th scope="col">{t("access.col.subject")}</th>
            <th scope="col">{t("access.col.roles")}</th>
            <th scope="col">{t("access.col.lastSeen")}</th>
            <th scope="col">{t("access.col.status")}</th>
            <th scope="col">{t("access.col.action")}</th>
          </tr>
        </thead>
        <tbody>
          {data.principals.map((s) => (
            <tr key={s.subject}>
              <th scope="row">{s.subject}</th>
              <td>
                {list(s.roles)}
                {s.privileged && ` (${t("access.privileged")})`}
              </td>
              <td>{when(s.last_seen_at)}</td>
              <td>{principalStatus(s)}</td>
              <td>
                {s.suspended && s.restore_requested_by ? (
                  <>
                    <button type="button" disabled={p.disabled} onClick={() => void p.onApproveRestore(s.subject)}>
                      {t("access.restore.approve", { subject: s.subject })}
                    </button>{" "}
                    <button type="button" disabled={p.disabled} onClick={() => void p.onCancelRestore(s.subject)}>
                      {t("access.restore.cancel", { subject: s.subject })}
                    </button>
                  </>
                ) : s.suspended ? (
                  <button type="button" disabled={p.disabled} onClick={() => void p.onRestore(s.subject)}>
                    {t("access.restore", { subject: s.subject })}
                  </button>
                ) : (
                  <button type="button" disabled={p.disabled} onClick={() => p.onStartSuspend(s.subject)}>
                    {t("access.suspend", { subject: s.subject })}
                  </button>
                )}
                {s.suspended && (s.suspension_confirmation === "pending" || s.suspension_confirmation === "overdue") && (
                  <>
                    {" "}
                    <button type="button" disabled={p.disabled} onClick={() => p.onStartConfirm(s.subject)}>
                      {t("access.confirmSuspension", { subject: s.subject })}
                    </button>
                  </>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {tot.suspensions_unconfirmed > 0 && (
        <p role="status">{t("access.unconfirmed", { count: tot.suspensions_unconfirmed, overdue: tot.suspensions_unconfirmed_overdue })}</p>
      )}
      {p.suspending && <SuspendForm key={p.suspending} subject={p.suspending} disabled={p.disabled} onSubmit={p.onSuspend} onCancel={p.onCancel} />}
      {p.confirming && (
        <DistinctPersonForm
          key={p.confirming}
          legend={t("access.confirmSuspension", { subject: p.confirming })}
          disabled={p.disabled}
          withComment={false}
          onSubmit={() => p.onConfirmSuspension(p.confirming as string)}
          onCancel={p.onCancel}
        />
      )}

      <h2>{t("access.grants")}</h2>
      {data.break_glass.length === 0 ? (
        <p>{t("access.grants.none")}</p>
      ) : (
        <table>
          <caption>{t("access.grants")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("access.col.grant")}</th>
              <th scope="col">{t("access.col.subject")}</th>
              <th scope="col">{t("access.col.reason")}</th>
              <th scope="col">{t("access.col.state")}</th>
              <th scope="col">{t("access.col.window")}</th>
              <th scope="col">{t("access.col.uses")}</th>
              <th scope="col">{t("access.col.review")}</th>
              <th scope="col">{t("access.col.action")}</th>
            </tr>
          </thead>
          <tbody>
            {data.break_glass.map((g) => (
              <tr key={g.id}>
                <th scope="row">{g.id}</th>
                <td>{g.subject}</td>
                <td>{g.reason}</td>
                <td>{g.state}</td>
                <td>{t("access.window", { from: formatDateTime(g.granted_at), to: formatDateTime(g.ended_at ?? g.expires_at) })}</td>
                <td>
                  {g.uses && g.uses.length > 0 ? (
                    <details>
                      <summary>{t("access.uses", { count: g.use_count })}</summary>
                      <ul>
                        {g.uses.map((u) => (
                          <li key={u.audit_seq}>{t("access.use", { seq: u.audit_seq, at: formatDateTime(u.at), action: u.action })}</li>
                        ))}
                      </ul>
                      {g.uses_truncated && <p className="hint">{t("access.uses.truncated")}</p>}
                    </details>
                  ) : (
                    t("access.uses", { count: g.use_count })
                  )}
                </td>
                <td>{reviewText(g)}</td>
                <td>
                  {g.state === "active" && (
                    <button type="button" disabled={p.disabled} onClick={() => void p.onEnd(g.id)}>
                      {t("access.end", { id: g.id })}
                    </button>
                  )}{" "}
                  {(g.review.status === "pending" || g.review.status === "overdue") && (
                    <button type="button" disabled={p.disabled} onClick={() => p.onStartReview(g.id)}>
                      {t("access.review", { id: g.id })}
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {p.reviewing && <ReviewForm key={p.reviewing} id={p.reviewing} disabled={p.disabled} onSubmit={p.onReview} onCancel={p.onCancel} />}

      <h2>{t("access.attest")}</h2>
      <p>
        {data.attestation.last_attested_at
          ? data.attestation.last_countersigned_by
            ? t("access.attest.last", {
                at: formatDateTime(data.attestation.last_attested_at),
                by: data.attestation.last_attested_by ?? t("common.none"),
                second: data.attestation.last_countersigned_by,
                due: when(data.attestation.due_again_at),
              })
            : t("access.attest.lastSingle", {
                at: formatDateTime(data.attestation.last_attested_at),
                by: data.attestation.last_attested_by ?? t("common.none"),
                due: when(data.attestation.due_again_at),
              })
          : t("access.attest.never")}
      </p>
      {data.attestation.overdue && <p role="status">{t("access.attest.overdue")}</p>}
      {data.attestation.pending ? (
        <>
          <p role="status">
            {t("access.attest.pending", {
              by: data.attestation.pending.signed_by,
              at: formatDateTime(data.attestation.pending.signed_at),
              role: data.attestation.pending.needs_role,
              until: formatDateTime(data.attestation.pending.valid_until),
            })}
          </p>
          <p>
            <button type="button" disabled={p.disabled} onClick={p.onStartCountersign}>
              {t("access.attest.countersign")}
            </button>{" "}
            <button type="button" disabled={p.disabled} onClick={() => void p.onWithdrawAttestation((data.attestation.pending as { id: string }).id)}>
              {t("access.attest.withdraw")}
            </button>
          </p>
          {p.countersigning && (
            <DistinctPersonForm
              legend={t("access.attest.countersign")}
              help={t("access.attest.countersign.help", { digest: data.digest.slice(0, 12), by: data.attestation.pending.signed_by })}
              submitLabel={t("access.attest.countersign.submit")}
              disabled={p.disabled}
              withComment
              onSubmit={(comment) => p.onCountersign((data.attestation.pending as { id: string }).id, comment)}
              onCancel={p.onCancel}
            />
          )}
        </>
      ) : (
        <AttestForm digest={data.digest} disabled={p.disabled} onSubmit={p.onAttest} />
      )}

      <h2>{t("access.limits")}</h2>
      <ul>
        {data.limits.map((l) => (
          <li key={l}>{l}</li>
        ))}
      </ul>
    </>
  );
}

function SuspendForm(p: { subject: string; disabled: boolean; onSubmit: (s: string, reason: string) => Promise<void>; onCancel: () => void }) {
  const [reason, setReason] = useState("");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void p.onSubmit(p.subject, reason.trim());
  };
  return (
    <form onSubmit={submit}>
      <p>{t("access.suspend.idp")}</p>
      <p>
        <label>
          {t("access.suspend.reason", { subject: p.subject })} <input value={reason} onChange={(e) => setReason(e.target.value)} required minLength={3} maxLength={300} size={50} />
        </label>
      </p>
      <button type="submit" disabled={p.disabled || reason.trim().length < 3}>
        {t("access.suspend.submit")}
      </button>{" "}
      <button type="button" onClick={p.onCancel}>
        {t("access.cancel")}
      </button>
    </form>
  );
}

function ReviewForm(p: {
  id: string;
  disabled: boolean;
  onSubmit: (id: string, outcome: "appropriate" | "inappropriate", comment: string) => Promise<void>;
  onCancel: () => void;
}) {
  const [outcome, setOutcome] = useState<"appropriate" | "inappropriate">("appropriate");
  const [comment, setComment] = useState("");
  const missing = outcome === "inappropriate" && comment.trim() === "";
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!missing) void p.onSubmit(p.id, outcome, comment.trim());
  };
  return (
    <form onSubmit={submit}>
      <fieldset>
        <legend>{t("access.review.outcome")}</legend>
        <label>
          <input type="radio" name="outcome" checked={outcome === "appropriate"} onChange={() => setOutcome("appropriate")} /> {t("access.review.appropriate")}
        </label>{" "}
        <label>
          <input type="radio" name="outcome" checked={outcome === "inappropriate"} onChange={() => setOutcome("inappropriate")} /> {t("access.review.inappropriate")}
        </label>
      </fieldset>
      <p>
        <label>
          {t("access.review.comment")} <input value={comment} onChange={(e) => setComment(e.target.value)} maxLength={300} size={50} />
        </label>
      </p>
      <button type="submit" disabled={p.disabled || missing}>
        {t("access.review.submit")}
      </button>{" "}
      <button type="button" onClick={p.onCancel}>
        {t("access.cancel")}
      </button>
    </form>
  );
}

/** The second person of a two-person step. The service cannot tell whether two accounts belong to one human, so it asks the person to
 *  say that they are a different one; the statement is sent and recorded. */
function DistinctPersonForm(p: {
  legend: string;
  help?: string;
  submitLabel?: string;
  disabled: boolean;
  withComment: boolean;
  onSubmit: (comment: string) => Promise<void>;
  onCancel: () => void;
}) {
  const [distinct, setDistinct] = useState(false);
  const [comment, setComment] = useState("");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (distinct) void p.onSubmit(comment.trim());
  };
  return (
    <form onSubmit={submit}>
      <fieldset>
        <legend>{p.legend}</legend>
        {p.help && <p className="hint">{p.help}</p>}
        <p>
          <label>
            <input type="checkbox" checked={distinct} onChange={(e) => setDistinct(e.target.checked)} /> {t("access.confirm.distinct")}
          </label>
        </p>
        {p.withComment && (
          <p>
            <label>
              {t("access.attest.comment")} <input value={comment} onChange={(e) => setComment(e.target.value)} maxLength={300} size={50} />
            </label>
          </p>
        )}
        <button type="submit" disabled={p.disabled || !distinct}>
          {p.submitLabel ?? t("access.confirm.submit")}
        </button>{" "}
        <button type="button" onClick={p.onCancel}>
          {t("access.cancel")}
        </button>
      </fieldset>
    </form>
  );
}

function AttestForm(p: { digest: string; disabled: boolean; onSubmit: (comment: string) => Promise<void> }) {
  const [comment, setComment] = useState("");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void p.onSubmit(comment.trim());
  };
  return (
    <form onSubmit={submit}>
      <p className="hint">{t("access.attest.help", { digest: p.digest.slice(0, 12) })}</p>
      <p>
        <label>
          {t("access.attest.comment")} <input value={comment} onChange={(e) => setComment(e.target.value)} maxLength={300} size={50} />
        </label>
      </p>
      <button type="submit" disabled={p.disabled}>
        {t("access.attest.submit")}
      </button>
    </form>
  );
}
