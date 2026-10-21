import { t } from "../i18n";

export function SyntheticBanner() {
  return (
    <div className="banner banner-synthetic" role="note">
      {t("banner.synthetic")}
    </div>
  );
}

export function OfflineBanner({ online }: { online: boolean }) {
  if (online) return null;
  return (
    <div className="banner banner-offline" role="alert">
      <strong>{t("banner.offline.title")}</strong> {t("banner.offline.body")}
    </div>
  );
}
