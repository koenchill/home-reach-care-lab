import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createClient, type Client } from "../api/client";
import { pendingStore } from "../auth/pending";
import { beginSignIn, completeSignIn, endApiSession, logoutLocation, readCallback, readConfig, RenewError, renewSession, revokeRefreshToken, SignInError, type OidcConfig, type SignInFailure } from "../auth/oidc";
import { OfflineQueue } from "../offline/queue";

export type SignInProblem = SignInFailure | "unexpected";

interface SessionValue {
  signedIn: boolean;
  /** When the current access token's own lifetime ends (milliseconds since 1970), or null when unknown (development token entry).
   *  The session ends then unless it is being renewed (`renews`). */
  expiresAt: number | null;
  /** True while the session is being renewed quietly (a refresh token is held and the cap on a session has not been reached). */
  renews: boolean;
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

/** Holds the access token and, if the provider issued one, the refresh token. Both are private fields: nothing outside this class can
 *  read them except through `get` and `refresh`, and neither is ever written to storage, logged, or put in a URL. */
class TokenVault {
  #token: string | null = null;
  #refresh: string | null = null;
  get(): string | null {
    return this.#token;
  }
  set(token: string): boolean {
    this.#token = token.trim() || null;
    return this.#token !== null;
  }
  refresh(): string | null {
    return this.#refresh;
  }
  setRefresh(token: string | null): void {
    this.#refresh = token && token.trim() ? token : null;
  }
  dropRefresh(): void {
    this.#refresh = null;
  }
  clear(): void {
    this.#token = null;
    this.#refresh = null;
  }
}

const MAX_TIMER_MS = 2 ** 31 - 1;
/** Renewal is attempted this long before the access token ends (or halfway through a token shorter than twice this). */
export const RENEW_LEAD_MS = 60_000;
/** After a failed attempt that may succeed later (no connection, provider busy), try again this often until the token ends. */
export const RENEW_RETRY_MS = 15_000;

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
  const [renews, setRenews] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const renewTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const startedAt = useRef(0); // when the person last signed in interactively: the cap on quiet renewal counts from here
  const generation = useRef(0); // bumped when the session ends or a new one starts, so an answer to an old renewal is ignored
  const acceptRef = useRef<((token: string, expiresInSeconds?: number, refreshToken?: string | null, renewal?: boolean) => void) | null>(null);
  const handled = useRef(false);
  const { config, problem: settingsProblem } = useMemo(() => oidc ?? readConfig(import.meta.env as Record<string, string | undefined>, window.location.origin), [oidc]);
  const [callback] = useState(() => (config ? readCallback(window.location.search) : null));

  const doFetch = useMemo<typeof fetch>(() => fetchImpl ?? ((...a: Parameters<typeof fetch>) => fetch(...a)), [fetchImpl]);

  const clear = useCallback(() => {
    generation.current += 1;
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    if (renewTimer.current) clearTimeout(renewTimer.current);
    renewTimer.current = null;
    vault.clear(); // the access token and any refresh token
    offline.purge(); // the cached visits and anything unsent go with the session
    setSignedIn(false);
    setExpiresAt(null);
    setRenews(false);
  }, [vault, offline]);

  const stopRenewal = useCallback(() => {
    if (renewTimer.current) clearTimeout(renewTimer.current);
    renewTimer.current = null;
    vault.dropRefresh();
    setRenews(false);
  }, [vault]);

  /** Plans the next quiet renewal of the access token, if the provider issued a refresh token and the cap on a session has not been
   *  reached. When renewal cannot continue the refresh token is dropped and the session ends with the current token, with the usual warning. */
  const armRenewal = useCallback(
    (expiresAtMs: number) => {
      if (renewTimer.current) clearTimeout(renewTimer.current);
      renewTimer.current = null;
      if (!config || !vault.refresh()) {
        setRenews(false);
        return;
      }
      const remaining = expiresAtMs - Date.now();
      const delay = Math.min(Math.max(remaining - RENEW_LEAD_MS, remaining / 2, 0), MAX_TIMER_MS);
      if (Date.now() + delay >= startedAt.current + config.maxSessionMs) {
        stopRenewal(); // the cap: a device left open does not stay signed in for ever
        return;
      }
      setRenews(true);
      const gen = generation.current;
      const attempt = async () => {
        renewTimer.current = null;
        const held = vault.refresh();
        if (!held || gen !== generation.current) return;
        try {
          const previous = vault.get();
          const r = await renewSession(config, held, doFetch);
          if (gen !== generation.current) return; // signed out (or signed in again) while the request was out
          // Retire the access token just replaced, and only that token, so a copy of it stops working and this session does not.
          if (previous && previous !== r.accessToken) await endApiSession(previous, doFetch, "token");
          if (gen !== generation.current) return;
          acceptRef.current?.(r.accessToken, r.expiresInSeconds, r.refreshToken ?? held, true);
        } catch (e) {
          if (gen !== generation.current) return;
          const left = expiresAtMs - Date.now();
          if (e instanceof RenewError && !e.permanent && left > 0) renewTimer.current = setTimeout(() => void attempt(), Math.min(RENEW_RETRY_MS, left));
          else stopRenewal();
        }
      };
      renewTimer.current = setTimeout(() => void attempt(), delay);
    },
    [config, vault, doFetch, stopRenewal],
  );

  const accept = useCallback(
    (token: string, expiresInSeconds?: number, refreshToken: string | null = null, renewal = false) => {
      const ok = vault.set(token);
      if (!renewal) {
        generation.current += 1; // a new interactive sign-in: nothing from an earlier session may act on it
        startedAt.current = Date.now();
      }
      vault.setRefresh(ok ? refreshToken : null);
      setSignedIn(ok);
      setExpiresAt(ok && expiresInSeconds ? Date.now() + expiresInSeconds * 1000 : null);
      if (timer.current) clearTimeout(timer.current);
      // End the session when the token's own lifetime ends, instead of waiting for the next request to fail.
      if (ok && expiresInSeconds) timer.current = setTimeout(clear, Math.min(expiresInSeconds * 1000, MAX_TIMER_MS));
      if (ok && expiresInSeconds) armRenewal(Date.now() + expiresInSeconds * 1000);
      else stopRenewal();
    },
    [vault, clear, armRenewal, stopRenewal],
  );
  useEffect(() => {
    acceptRef.current = accept;
  }, [accept]);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
    if (renewTimer.current) clearTimeout(renewTimer.current);
  }, []);

  useEffect(() => {
    if (!callback || !config || handled.current) return;
    handled.current = true; // the provider's code is single-use; StrictMode's second effect run must not spend it twice
    // Take the code out of the address bar and history straight away, so it is not left behind or sent anywhere.
    window.history.replaceState(null, "", window.location.pathname + window.location.hash);
    setCompleting(true);
    completeSignIn(config, callback, pendingStore(), doFetch)
      .then((r) => {
        accept(r.accessToken, r.expiresInSeconds, r.refreshToken);
        if (r.returnTo) window.location.hash = r.returnTo;
      })
      .catch((e: unknown) => setProblem(e instanceof SignInError ? e.failure : "unexpected"))
      .finally(() => setCompleting(false));
  }, [callback, config, doFetch, accept]);

  const client = useMemo(() => createClient({ getToken: () => vault.get(), onUnauthenticated: clear, fetchImpl }), [vault, clear, fetchImpl]);

  const value = useMemo<SessionValue>(() => {
    const signOut = () => {
      const access = vault.get();
      const refresh = vault.refresh();
      clear(); // drops both tokens before either request, so a slow answer cannot keep the session alive
      const go = () => {
        const away = config ? logoutLocation(config) : null;
        if (away) navigate(away);
      };
      const afterApi = () => {
        if (config?.revocationUrl && refresh) void revokeRefreshToken(config, refresh, doFetch).finally(go);
        else go();
      };
      // End the access token at the API before leaving for the provider, so a copy of it stops working. A refusal or a
      // timeout does not stop sign-out. The snapshot is the only copy still held, and only for this one request.
      if (access) void endApiSession(access, doFetch).finally(afterApi);
      else afterApi();
    };
    const signIn = (token: string) => accept(token);
    const startSso = () => {
      if (!config) return;
      setProblem(null);
      beginSignIn(config, pendingStore(), navigate, window.location.hash).catch(() => setProblem("unexpected"));
    };
    return {
      signedIn, expiresAt, renews, client, offline, signIn, signOut, devTokenSignIn,
      ssoConfigured: config !== null, ssoSettingsProblem: settingsProblem, startSso, completing, problem,
    };
  }, [client, offline, signedIn, expiresAt, renews, vault, clear, accept, config, settingsProblem, navigate, doFetch, devTokenSignIn, completing, problem]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useSession(): SessionValue {
  const v = useContext(Ctx);
  if (!v) throw new Error("useSession must be used inside SessionProvider");
  return v;
}
