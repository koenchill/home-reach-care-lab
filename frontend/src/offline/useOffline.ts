import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ApiError } from "../api/client";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";
import type { Snapshot } from "./queue";

export const RETRY_MS = 15_000;

export function useOfflineSnapshot(): Snapshot {
  const { offline } = useSession();
  return useSyncExternalStore(offline.subscribe, offline.snapshot);
}

/** Sends queued events whenever there is a connection and something waiting, and asks the browser to warn before the page is closed
 *  while events are unsent (they live in memory only). Mounted once, for a signed-in session. */
export function useOfflineSync(): void {
  const { client, offline } = useSession();
  const online = useOnline();
  const snap = useOfflineSnapshot();
  const busy = useRef(false);
  const [retry, setRetry] = useState(0);
  const waiting = snap.pending.length;

  useEffect(() => {
    if (!online || waiting === 0 || busy.current) return;
    const batch = offline.nextBatch();
    if (!batch) return;
    busy.current = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    client
      .offlineSync(batch.leaseToken, batch.deviceId, batch.events)
      .then((r) => {
        busy.current = false; // before settling: settling re-renders, and the effect must be free to send what arrived meanwhile
        offline.settle(r.results);
      })
      .catch((e: unknown) => {
        busy.current = false;
        if (e instanceof ApiError && e.status >= 400 && e.status < 500 && e.status !== 429 && e.status !== 401) {
          offline.fail(batch.events, e.code, e.message); // refused outright: do not retry forever
        } else {
          timer = setTimeout(() => setRetry((n) => n + 1), RETRY_MS); // offline again, server busy or down: try later
        }
      });
    return () => {
      if (timer) clearTimeout(timer);
    };
  }, [online, waiting, snap.revision, retry, client, offline]);

  useEffect(() => {
    if (waiting === 0) return;
    const guard = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [waiting]);
}
