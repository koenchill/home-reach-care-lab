import { useState, type FormEvent } from "react";
import { t } from "../i18n";
import { useSession } from "../state/session";

export function SignIn() {
  const { signIn } = useSession();
  const [token, setToken] = useState("");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    signIn(token);
    setToken("");
  };
  return (
    <section aria-labelledby="signin-h">
      <h1 id="signin-h">{t("signin.title")}</h1>
      <p>{t("signin.help")}</p>
      <form onSubmit={submit}>
        <label htmlFor="token">{t("signin.token")}</label>
        <input id="token" name="token" type="password" autoComplete="off" required value={token} onChange={(e) => setToken(e.target.value)} />
        <p className="hint">{t("signin.memory")}</p>
        <button type="submit">{t("signin.submit")}</button>
      </form>
    </section>
  );
}
