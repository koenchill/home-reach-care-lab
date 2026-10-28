import { en, type MessageKey } from "./en";

export type { MessageKey };

/** H0.7 has not named a locale list or a translation owner. English is the only catalog. */
export const SUPPORTED_LOCALES = ["en"] as const;
export const TRANSLATION_OWNER: string | null = null;

/** Look up a message and fill `{name}` placeholders. A missing key or placeholder fails loudly (caught by tests). */
export function t(key: MessageKey, params: Record<string, string | number> = {}): string {
  const template: string | undefined = en[key];
  if (template === undefined) throw new Error(`missing message: ${String(key)}`);
  return template.replace(/\{(\w+)\}/g, (_, name: string) => {
    const v = params[name];
    if (v === undefined) throw new Error(`missing parameter '${name}' for message '${String(key)}'`);
    return String(v);
  });
}
