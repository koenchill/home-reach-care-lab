import type { ApiError } from "../api/client";
import { t } from "../i18n";

export function describeError(e: ApiError): string {
  if (e.code === "network_unavailable") return t("error.network");
  if (e.status === 401) return t("error.unauthenticated");
  if (e.status === 403) return t("error.forbidden");
  return t("error.generic", { code: e.code, requestId: e.requestId || "none" });
}

export function ErrorNotice({ error, onRetry }: { error: ApiError; onRetry?: () => void }) {
  return (
    <div role="alert" className="notice notice-error">
      <h2>{t("error.title")}</h2>
      <p>{describeError(error)}</p>
      {onRetry && (
        <button type="button" onClick={onRetry}>
          {t("common.retry")}
        </button>
      )}
    </div>
  );
}

export function Loading() {
  return (
    <p role="status" aria-live="polite">
      {t("common.loading")}
    </p>
  );
}
