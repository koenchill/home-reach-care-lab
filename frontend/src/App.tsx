import { useEffect, useState } from "react";
import { OfflineBanner, SyntheticBanner } from "./components/Banners";
import { OfflineStrip } from "./components/OfflineStrip";
import { SafetyStrip } from "./components/SafetyStrip";
import { SessionStrip } from "./components/SessionStrip";
import { t } from "./i18n";
import { AccessReview } from "./pages/AccessReview";
import { AccessMatrixPage } from "./pages/AccessMatrix";
import { AuditChain } from "./pages/AuditChain";
import { Disclosures } from "./pages/Disclosures";
import { DegradedModes } from "./pages/DegradedModes";
import { DecisionPackets } from "./pages/DecisionPackets";
import { HumanGates } from "./pages/HumanGates";
import { OpenWork } from "./pages/OpenWork";
import { RecoveryEpoch } from "./pages/RecoveryEpoch";
import { EvaluationReport } from "./pages/EvaluationReport";
import { ModelMonitoring } from "./pages/ModelMonitoring";
import { PowerCalculation } from "./pages/PowerCalculation";
import { ExperimentLookup } from "./pages/ExperimentLookup";
import { Downtime } from "./pages/Downtime";
import { EmergencyAccess } from "./pages/EmergencyAccess";
import { IdentityReviews } from "./pages/IdentityReviews";
import { LegalHolds } from "./pages/LegalHolds";
import { MyVisits } from "./pages/MyVisits";
import { CompleteVisit } from "./pages/CompleteVisit";
import { Reconciliation } from "./pages/Reconciliation";
import { ReferralDetail } from "./pages/ReferralDetail";
import { ReferralList } from "./pages/ReferralList";
import { SafetyAlerts } from "./pages/SafetyAlerts";
import { SignIn } from "./pages/SignIn";
import { Workspace } from "./pages/Workspace";
import { useOnline } from "./state/online";
import { useSession } from "./state/session";

function useHash(): string {
  const [hash, setHash] = useState(() => window.location.hash || "#/");
  useEffect(() => {
    const on = () => setHash(window.location.hash || "#/");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
}

export function App() {
  const { signedIn, signOut } = useSession();
  const online = useOnline();
  const hash = useHash();

  let page;
  const m = /^#\/referrals\/([^/]+)$/.exec(hash);
  if (!signedIn) page = <SignIn />;
  else if (m?.[1]) page = <ReferralDetail id={decodeURIComponent(m[1])} />;
  else if (hash === "#/referrals") page = <ReferralList />;
  else if (hash === "#/downtime") page = <Downtime />;
  else if (hash === "#/access") page = <AccessReview />;
  else if (hash === "#/access-matrix") page = <AccessMatrixPage />;
  else if (hash === "#/audit") page = <AuditChain />;
  else if (hash === "#/emergency-access") page = <EmergencyAccess />;
  else if (hash === "#/visits") page = <MyVisits />;
  else if (hash === "#/complete-visit") page = <CompleteVisit />;
  else if (hash === "#/safety") page = <SafetyAlerts />;
  else if (hash === "#/identity-reviews") page = <IdentityReviews />;
  else if (hash === "#/legal-holds") page = <LegalHolds />;
  else if (hash === "#/disclosures") page = <Disclosures />;
  else if (hash === "#/reconciliation") page = <Reconciliation />;
  else if (hash === "#/degraded") page = <DegradedModes />;
  else if (hash === "#/human-gates") page = <HumanGates />;
  else if (hash === "#/open-work") page = <OpenWork />;
  else if (hash === "#/decisions") page = <DecisionPackets />;
  else if (hash === "#/recovery-epoch") page = <RecoveryEpoch />;
  else if (hash === "#/evaluation") page = <EvaluationReport />;
  else if (hash === "#/monitoring") page = <ModelMonitoring />;
  else if (hash === "#/power") page = <PowerCalculation />;
  else if (hash === "#/experiment") page = <ExperimentLookup />;
  else page = <Workspace />;

  return (
    <>
      <a className="skip" href="#main">
        {t("app.skip")}
      </a>
      <header>
        <SyntheticBanner />
        <OfflineBanner online={online} />
        {signedIn && <SessionStrip />}
        {signedIn && <OfflineStrip />}
        {signedIn && hash !== "#/safety" && <SafetyStrip />}
        <div className="bar">
          <span className="brand">{t("app.title")}</span>
          {signedIn && (
            <nav aria-label={t("app.nav.label")}>
              <a href="#/">{t("nav.workspace")}</a> <a href="#/referrals">{t("nav.referrals")}</a> <a href="#/identity-reviews">{t("nav.identity")}</a> <a href="#/legal-holds">{t("nav.legalHolds")}</a> <a href="#/disclosures">{t("nav.disclosures")}</a> <a href="#/reconciliation">{t("nav.reconciliation")}</a> <a href="#/degraded">{t("nav.degraded")}</a> <a href="#/human-gates">{t("nav.gates")}</a> <a href="#/decisions">{t("nav.start")}</a> <a href="#/open-work">{t("nav.openWork")}</a> <a href="#/recovery-epoch">{t("nav.epoch")}</a> <a href="#/evaluation">{t("nav.evaluation")}</a> <a href="#/monitoring">{t("nav.monitoring")}</a> <a href="#/power">{t("nav.power")}</a> <a href="#/experiment">{t("nav.experiment")}</a> <a href="#/visits">{t("nav.visits")}</a> <a href="#/complete-visit">{t("nav.complete")}</a> <a href="#/safety">{t("nav.safety")}</a> <a href="#/downtime">{t("nav.downtime")}</a> <a href="#/access">{t("nav.access")}</a> <a href="#/access-matrix">{t("nav.matrix")}</a> <a href="#/audit">{t("nav.audit")}</a>{" "}
              <a href="#/emergency-access">{t("nav.emergency")}</a>{" "}
              <button type="button" onClick={signOut}>
                {t("nav.signOut")}
              </button>
            </nav>
          )}
        </div>
      </header>
      <main id="main" tabIndex={-1}>
        {page}
      </main>
    </>
  );
}
