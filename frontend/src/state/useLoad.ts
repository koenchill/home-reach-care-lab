import { useEffect, useRef, useState } from "react";
import { ApiError } from "../api/client";

export type Load<T> = { status: "loading" } | { status: "ok"; data: T } | { status: "error"; error: ApiError };

/** Run an async loader whenever `key` changes or `reload` is called. A result belongs to the key it was fetched for, so a
 *  stale response from an earlier key can never be shown (status simply reads "loading" until the new result arrives). */
export function useLoad<T>(loader: () => Promise<T>, key: string): [Load<T>, () => void] {
  const [tick, setTick] = useState(0);
  const fullKey = `${key}#${tick}`;
  const [result, setResult] = useState<{ key: string; load: Load<T> } | null>(null);
  const loaderRef = useRef(loader);
  useEffect(() => {
    loaderRef.current = loader;
  });
  useEffect(() => {
    let live = true;
    loaderRef.current().then(
      (data) => live && setResult({ key: fullKey, load: { status: "ok", data } }),
      (e: unknown) =>
        live &&
        setResult({
          key: fullKey,
          load: { status: "error", error: e instanceof ApiError ? e : new ApiError("unknown_error", String(e), 0, "") },
        }),
    );
    return () => {
      live = false;
    };
  }, [fullKey]);
  const load: Load<T> = result && result.key === fullKey ? result.load : { status: "loading" };
  return [load, () => setTick((n) => n + 1)];
}
