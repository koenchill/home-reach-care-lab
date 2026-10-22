import { useEffect, useState } from "react";
import { t } from "../i18n";
import { useOfflineSnapshot } from "../offline/useOffline";
import { useSession } from "../state/session";

export const WARN_BEFORE_MS = 5 * 60 * 1000;
export const TICK_MS = 10_000;

/** Tells a signed-in person, before it happens, that the session is about to end. It stays quiet while the session is being renewed
 *  (`adr/0004-oidc-identity.md`) and appears when renewal is not possible: the provider issued no refresh token, refused it, or the cap on a
 *  session was reached. Ending a session removes anything not yet sent, so a clinician with unsent offline events needs to know
 *  while there is still time to get a connection. Signing in again from here is offered only when nothing is waiting, because the
 *  sign-in redirect leaves the page and memory with it. Shown only when the sign-in told us when the token ends. */
export function SessionStrip() {
  const { expiresAt, renews, ssoConfigured, startSso } = useSession();
  const snap = useOfflineSnapshot();
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (expiresAt === null) return;
    const id = setInterval(() => setNow(Date.now()), TICK_MS);
    return () => clearInterval(id);
  }, [expiresAt]);

  if (expiresAt === null || renews) return null; // a session that is being renewed quietly needs no warning; if renewal stops, this appears
  const left = expiresAt - now;
  if (left > WARN_BEFORE_MS || left <= 0) return null; // at zero the session has already ended and the sign-in page is showing
  const waiting = snap.pending.length;
  const minutes = Math.max(1, Math.ceil(left / 60_000));
  return (
    <div className="banner banner-offline" role={left <= 60_000 ? "alert" : "status"}>
      <span>{left <= 60_000 ? t("session.strip.minute") : t("session.strip.ends", { minutes })} </span>
      {waiting > 0 ? (
        <span>{t("session.strip.unsent", { count: waiting })} </span>
      ) : (
        ssoConfigured && (
          <button type="button" onClick={startSso}>
            {t("session.strip.renew")}
          </button>
        )
      )}
    </div>
  );
}
