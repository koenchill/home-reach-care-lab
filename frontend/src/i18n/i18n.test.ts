import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { en } from "./en";
import { SUPPORTED_LOCALES, TRANSLATION_OWNER, t } from "./index";

const SRC = join(process.cwd(), "src");

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n);
    if (statSync(p).isDirectory()) return n === "test" || n === "api" ? [] : sources(p);
    return /\.(ts|tsx)$/.test(n) && !/\.test\./.test(n) ? [p] : [];
  });
}

describe("i18n externalization", () => {
  const files = sources(SRC);
  const used = new Set<string>();
  for (const f of files) for (const m of readFileSync(f, "utf8").matchAll(/\bt\(\s*"([\w.]+)"/g)) if (m[1]) used.add(m[1]);

  it("every message key used in the UI exists in the catalog", () => {
    expect([...used].filter((k) => !(k in en))).toEqual([]);
  });

  it("the catalog has no dead keys", () => {
    expect(Object.keys(en).filter((k) => !used.has(k))).toEqual([]);
  });

  it("components contain no hard-coded sentences (text nodes outside t())", () => {
    const offenders: string[] = [];
    for (const f of files.filter((x) => x.endsWith(".tsx"))) {
      for (const m of readFileSync(f, "utf8").matchAll(/>\s*([A-Z][a-z]+(?: [a-z]+)+[^<{]*)\s*</g)) offenders.push(`${f}: ${m[1]}`);
    }
    expect(offenders).toEqual([]);
  });

  it("fills placeholders and fails loudly on a missing parameter", () => {
    expect(t("detail.title", { id: "S-1" })).toBe("Referral S-1");
    expect(() => t("detail.title")).toThrow(/missing parameter/);
  });

  it("only English is shipped until a human translation review exists", () => {
    expect(readdirSync(join(SRC, "i18n")).filter((n) => /^[a-z]{2}(-[A-Z]{2})?\.ts$/.test(n))).toEqual(["en.ts"]);
    expect(SUPPORTED_LOCALES).toEqual(["en"]);
    expect(TRANSLATION_OWNER).toBeNull();
  });
});
