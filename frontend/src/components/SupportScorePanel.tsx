import { t } from "../i18n";
import { useSession } from "../state/session";
import { useLoad } from "../state/useLoad";
import { formatDateTime } from "./format";

/** The only place a score appears. It renders nothing when the API says no score is available (shadow mode, holdout,
 *  stale, or the role may not view it) so the absence of a score reveals nothing about why. It is never shown offline. */
export function SupportScorePanel({ referralId, online }: { referralId: string; online: boolean }) {
  if (!online) {
    return (
      <section aria-labelledby="score-h">
        <h2 id="score-h">{t("score.title")}</h2>
        <p>{t("score.offline")}</p>
      </section>
    );
  }
  return <OnlineScore referralId={referralId} />;
}

function OnlineScore({ referralId }: { referralId: string }) {
  const { client } = useSession();
  const [state] = useLoad(() => client.supportScore(referralId), `score:${referralId}`);
  if (state.status !== "ok") return null; // loading, or any refusal: show nothing
  const s = state.data;
  return (
    <section aria-labelledby="score-h">
      <h2 id="score-h">{t("score.title")}</h2>
      {s.demo_only && <p role="note">{t("score.demo")}</p>}
      <p>{t("score.value", { percent: Math.round(s.probability * 100) })}</p>
      <p>{s.above_operating_point ? t("score.above") : t("score.below")}</p>
      <p>{t("score.model", { model: s.model_version, features: s.feature_version })}</p>
      <p>{t("score.computed", { at: formatDateTime(s.computed_at), until: formatDateTime(s.expires_at) })}</p>
      <details>
        <summary>{t("score.inputs")}</summary>
        <ul>
          {Object.entries(s.inputs).map(([k, v]) => (
            <li key={k}>
              {k}: {v}
            </li>
          ))}
        </ul>
      </details>
      <ul>
        {s.caveats.map((c) => (
          <li key={c}>{c}</li>
        ))}
      </ul>
      <p>{t("score.never")}</p>
    </section>
  );
}
