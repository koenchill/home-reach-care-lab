import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createClient, type Client } from "../api/client";
import { pendingStore } from "../auth/pending";
import { beginSignIn, completeSignIn, logoutLocation, readCallback, readConfig, SignInError, type OidcConfig, type SignInFailure } from "../auth/oidc";
import { OfflineQueue } from "../offline/queue";

export type SignInProblem = SignInFailure | "unexpected";

interface SessionValue {
  signedIn: boolean;
  /** When the access token's own lifetime ends (milliseconds since 1970), or null when unknown (development token entry). The session
   *  ends then; nothing renews it. */
  expiresAt: number | null;
  client: Client;
  /** Offline work queue (memory only). Emptied whenever the session ends: sign-out, expiry, or a refused token. */
  offline: OfflineQueue;
  /** Development sign-in by pasting a token. Only offered when `devTokenSignIn` is on (development builds). */
  signIn: (token: string) => void;
  signOut: () => void;
  devTokenSignIn: boolean;
  /** Organization single sign-on. `ssoConfigured` is false when no `VITE_OIDC_*` settings exist. */
  ssoConfigured: boolean;
  ssoSettingsProblem: string | null;
  startSso: () => void;
  completing: boolean;
  problem: SignInProblem | null;
}

const Ctx = createContext<SessionValue | null>(null);

class TokenVault {
  #token: string | null = null;
  get(): string | null {
    return this.#token;
  }
  set(token: string): boolean {
    this.#token = token.trim() || null;
    return this.#token !== null;
  }
  clear(): void {
    this.#token = null;
  }
}

const MAX_TIMER_MS = 2 ** 31 - 1;

export interface SessionProps {
  children: ReactNode;
  fetchImpl?: typeof fetch;
  /** Provider settings; defaults to the build's `VITE_OIDC_*` values. Tests pass their own. */
  oidc?: { config: OidcConfig | null; problem: string | null };
  /** Allow pasting a token. Defaults to development builds only. */
  devTokenSignIn?: boolean;
  navigate?: (url: string) => void;
}

/** The access token lives only in this component's memory: nothing is written to browser storage or cookies, so a shared
 *  device keeps no clinical data or credentials after the tab closes. (Single sign-on keeps a short-lived, credential-free
 *  record in sessionStorage across the redirect to the provider; see `auth/oidc.ts`.) */
export function SessionProvider({ children, fetchImpl, oidc, devTokenSignIn = import.meta.env.DEV, navigate = (u) => window.location.assign(u) }: SessionProps) {
  const [vault] = useState(() => new TokenVault());
  const [offline] = useState(() => new OfflineQueue());
  const [signedIn, setSignedIn] = useState(false);
  const [expiresAt, setExpiresAt] = useState<number | null>(null);
  const [completing, setCompleting] = useState(false);
  const [problem, setProblem] = useState<SignInProblem | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const handled = useRef(false);
  const { config, problem: settingsProblem } = useMemo(() => oidc ?? readConfig(import.meta.env as Record<string, string | undefined>, window.location.origin), [oidc]);
  const [callback] = useState(() => (config ? readCallback(window.location.search) : null));

  const clear = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    vault.clear();
    offline.purge(); // the cached visits and anything unsent go with the session
    setSignedIn(false);
    setExpiresAt(null);
  }, [vault, offline]);

  const accept = useCallback(
    (token: string, expiresInSeconds?: number) => {
      const ok = vault.set(token);
      setSignedIn(ok);
      setExpiresAt(ok && expiresInSeconds ? Date.now() + expiresInSeconds * 1000 : null);
      if (timer.current) clearTimeout(timer.current);
      // End the session when the token's own lifetime ends, instead of waiting for the next request to fail.
      if (ok && expiresInSeconds) timer.current = setTimeout(clear, Math.min(expiresInSeconds * 1000, MAX_TIMER_MS));
    },
    [vault, clear],
  );

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  useEffect(() => {
    if (!callback || !config || handled.current) return;
    handled.current = true; // the provider's code is single-use; StrictMode's second effect run must not spend it twice
    // Take the code out of the address bar and history straight away, so it is not left behind or sent anywhere.
    window.history.replaceState(null, "", window.location.pathname + window.location.hash);
    setCompleting(true);
    completeSignIn(config, callback, pendingStore(), fetchImpl ?? ((...a: Parameters<typeof fetch>) => fetch(...a)))
      .then((r) => {
        accept(r.accessToken, r.expiresInSeconds);
        if (r.returnTo) window.location.hash = r.returnTo;
      })
      .catch((e: unknown) => setProblem(e instanceof SignInError ? e.failure : "unexpected"))
      .finally(() => setCompleting(false));
  }, [callback, config, fetchImpl, accept]);

  const value = useMemo<SessionValue>(() => {
    const signOut = () => {
      clear();
      const away = config ? logoutLocation(config) : null;
      if (away) navigate(away);
    };
    const signIn = (token: string) => accept(token);
    const startSso = () => {
      if (!config) return;
      setProblem(null);
      beginSignIn(config, pendingStore(), navigate, window.location.hash).catch(() => setProblem("unexpected"));
    };
    const client = createClient({ getToken: () => vault.get(), onUnauthenticated: clear, fetchImpl });
    return {
      signedIn, expiresAt, client, offline, signIn, signOut, devTokenSignIn,
      ssoConfigured: config !== null, ssoSettingsProblem: settingsProblem, startSso, completing, problem,
    };
  }, [vault, offline, signedIn, expiresAt, fetchImpl, clear, accept, config, settingsProblem, navigate, devTokenSignIn, completing, problem]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useSession(): SessionValue {
  const v = useContext(Ctx);
  if (!v) throw new Error("useSession must be used inside SessionProvider");
  return v;
}
