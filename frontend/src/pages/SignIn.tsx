import { useState, type FormEvent } from "react";
import { t } from "../i18n";
import { useSession, type SignInProblem } from "../state/session";

function problemText(p: SignInProblem): string {
  switch (p) {
    case "denied":
      return t("signin.problem.denied");
    case "expired":
      return t("signin.problem.expired");
    case "mismatch":
      return t("signin.problem.mismatch");
    case "network":
      return t("signin.problem.network");
    default:
      return t("signin.problem.exchange");
  }
}

export function SignIn() {
  const { signIn, devTokenSignIn, ssoConfigured, ssoSettingsProblem, startSso, completing, problem } = useSession();
  const [token, setToken] = useState("");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    signIn(token);
    setToken("");
  };
  if (completing) {
    return (
      <section aria-labelledby="signin-h">
        <h1 id="signin-h">{t("signin.title")}</h1>
        <p role="status">{t("signin.completing")}</p>
      </section>
    );
  }
  return (
    <section aria-labelledby="signin-h">
      <h1 id="signin-h">{t("signin.title")}</h1>
      {problem && <p role="alert">{problemText(problem)}</p>}
      {ssoSettingsProblem && <p role="alert">{t("signin.misconfigured")}</p>}
      {ssoConfigured && (
        <>
          <p>{t("signin.sso.help")}</p>
          <button type="button" onClick={startSso}>
            {t("signin.sso.button")}
          </button>
        </>
      )}
      {!ssoConfigured && !ssoSettingsProblem && !devTokenSignIn && <p>{t("signin.unavailable")}</p>}
      {devTokenSignIn && (
        <>
          <p>{t("signin.help")}</p>
          <form onSubmit={submit}>
            <label htmlFor="token">{t("signin.token")}</label>
            <input id="token" name="token" type="password" autoComplete="off" required value={token} onChange={(e) => setToken(e.target.value)} />
            <p className="hint">{t("signin.memory")}</p>
            <button type="submit">{t("signin.submit")}</button>
          </form>
        </>
      )}
    </section>
  );
}
