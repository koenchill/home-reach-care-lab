import { createContext, useContext, useMemo, useState, type ReactNode } from "react";
import { createClient, type Client } from "../api/client";

interface SessionValue {
  signedIn: boolean;
  client: Client;
  signIn: (token: string) => void;
  signOut: () => void;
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

/** The access token lives only in this component's memory: nothing is written to browser storage or cookies, so a shared
 *  device keeps no clinical data or credentials after the tab closes. */
export function SessionProvider({ children, fetchImpl }: { children: ReactNode; fetchImpl?: typeof fetch }) {
  const [vault] = useState(() => new TokenVault());
  const [signedIn, setSignedIn] = useState(false);

  const value = useMemo<SessionValue>(() => {
    const signOut = () => {
      vault.clear();
      setSignedIn(false);
    };
    const signIn = (token: string) => {
      setSignedIn(vault.set(token));
    };
    const client = createClient({ getToken: () => vault.get(), onUnauthenticated: signOut, fetchImpl });
    return { signedIn, client, signIn, signOut };
  }, [vault, signedIn, fetchImpl]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useSession(): SessionValue {
  const v = useContext(Ctx);
  if (!v) throw new Error("useSession must be used inside SessionProvider");
  return v;
}
