import { useEffect, useState } from "react";
import { ApiError } from "../api/client";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";

const POLL_MS = 30_000;

interface Counts {
  open: number;
  unacknowledged: number;
}

/** Shown on every page except the alerts page itself, for people allowed to see lone-worker alerts. It asks the same question as the
 *  alerts page every 30 seconds. Someone who may not see alerts gets a refusal on the first try and is not asked again; nothing is shown
 *  to them. A responder whose list cannot be refreshed is told so, because "no banner" must never be mistaken for "no alert".
 *  It does not call or message anyone: it only helps a supervisor who has the application open. */
export function SafetyStrip() {
  const { client } = useSession();
  const online = useOnline();
  const [counts, setCounts] = useState<Counts | null>(null);
  const [stale, setStale] = useState(false);

  useEffect(() => {
    let stopped = false;
    let latest = 0;
    const stop = () => {
      stopped = true;
      clearInterval(timer); // only ever called after `timer` exists: from the cleanup, or from an answer to a request
    };
    const poll = () => {
      const mine = ++latest;
      client.safetyAlerts().then(
        (d) => {
          if (stopped || mine !== latest) return; // never let an older answer replace a newer one
          setCounts({ open: d.alerts.filter((a) => a.state !== "closed").length, unacknowledged: d.alerts.filter((a) => a.state === "open").length });
          setStale(false);
        },
        (e: unknown) => {
          if (stopped || mine !== latest) return;
          if (e instanceof ApiError && e.status === 403) {
            stop(); // not a responder
            setCounts(null);
            setStale(false);
            return;
          }
          setStale(true);
        },
      );
    };
    const timer = setInterval(poll, POLL_MS);
    poll();
    return stop;
  }, [client, online]);

  if (!counts) return null; // never learned this person is a responder: say nothing
  if (counts.open === 0 && !stale) return null; // nothing to act on, and the list is current
  return (
    <div className="banner banner-safety" role={counts.unacknowledged > 0 ? "alert" : "status"}>
      {counts.open > 0 && <span>{t("safety.strip.open", { open: counts.open, unacknowledged: counts.unacknowledged })} </span>}
      {stale && <span>{t("safety.strip.stale")} </span>}
      <a href="#/safety">{t("safety.strip.link")}</a>
    </div>
  );
}
