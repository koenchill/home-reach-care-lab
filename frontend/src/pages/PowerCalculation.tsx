import { useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import type { PowerIn, PowerResult } from "../api/types";
import { t } from "../i18n";
import { useOnline } from "../state/online";
import { useSession } from "../state/session";

function num(raw: string): number | null {
  if (raw.trim() === "") return null;
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
}

/** Sample size per arm. The page does not create an experiment and it does not start one. */
export function PowerCalculation() {
  const { client } = useSession();
  const online = useOnline();
  const [baseline, setBaseline] = useState("");
  const [effect, setEffect] = useState("");
  const [alpha, setAlpha] = useState("0.05");
  const [power, setPower] = useState("0.8");
  const [result, setResult] = useState<PowerResult | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const body: PowerIn | null = (() => {
    const baselineRate = num(baseline);
    const minDetectable = num(effect);
    const a = num(alpha);
    const p = num(power);
    if (baselineRate === null || minDetectable === null || a === null || p === null) return null;
    return { baseline_rate: baselineRate, min_detectable_effect: minDetectable, alpha: a, power: p };
  })();

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!online || busy || !body) return;
    setBusy(true);
    setFailure(null);
    setResult(null);
    try {
      setResult(await client.powerCalculation(body));
    } catch (err) {
      const api = err instanceof ApiError ? err : new ApiError("unknown_error", String(err), 0, "");
      setFailure(t("power.failed", { message: api.message }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="power-h">
      <p>
        <a href="#/">{t("common.back")}</a>
      </p>
      <h1 id="power-h">{t("power.title")}</h1>
      <p>{t("power.help")}</p>
      {!online && <p role="status">{t("power.offline")}</p>}
      {failure && <p role="alert">{failure}</p>}
      <form onSubmit={(e) => void submit(e)}>
        <fieldset>
          <legend>{t("power.legend")}</legend>
          <p>
            <label>
              {t("power.baseline")} <input value={baseline} onChange={(e) => setBaseline(e.target.value)} inputMode="decimal" size={10} />
            </label>
          </p>
          <p>
            <label>
              {t("power.effect")} <input value={effect} onChange={(e) => setEffect(e.target.value)} inputMode="decimal" size={10} />
            </label>
          </p>
          <p>
            <label>
              {t("power.alpha")} <input value={alpha} onChange={(e) => setAlpha(e.target.value)} inputMode="decimal" size={10} />
            </label>
          </p>
          <p>
            <label>
              {t("power.power")} <input value={power} onChange={(e) => setPower(e.target.value)} inputMode="decimal" size={10} />
            </label>
          </p>
          <button type="submit" disabled={!online || busy || body === null}>
            {t("power.submit")}
          </button>
        </fieldset>
      </form>
      {result && (
        <>
          <p>{t("power.perArm", { n: String(result.required_per_arm) })}</p>
          <p>{result.assumptions.test}</p>
          <p>{result.assumptions.equal_allocation ? t("power.equal") : t("power.unequal")}</p>
        </>
      )}
    </section>
  );
}
