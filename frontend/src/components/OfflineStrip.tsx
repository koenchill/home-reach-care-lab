import { t } from "../i18n";
import { useOfflineSnapshot, useOfflineSync } from "../offline/useOffline";

/** Mounted for a signed-in session only. Sends waiting offline events when there is a connection, and tells the user, on every page,
 *  that events exist only in this page (so they do not close it) and when the server did not accept some. */
export function OfflineStrip() {
  useOfflineSync();
  const snap = useOfflineSnapshot();
  const waiting = snap.pending.length;
  const problems = snap.problems.length;
  if (waiting === 0 && problems === 0) return null;
  return (
    <div className="banner banner-offline" role="status">
      {waiting > 0 && <span>{t("offline.strip.waiting", { count: waiting })}</span>}
      {waiting > 0 && problems > 0 && " "}
      {problems > 0 && <span>{t("offline.strip.problems", { count: problems })}</span>} <a href="#/visits">{t("offline.strip.link")}</a>
    </div>
  );
}
