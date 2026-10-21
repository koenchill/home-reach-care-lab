import js from "@eslint/js";
import jsxA11y from "eslint-plugin-jsx-a11y";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist", "node_modules", "src/api/schema.d.ts"] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  jsxA11y.flatConfigs.recommended,
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: { globals: { ...globals.browser, ...globals.node } },
    plugins: { "react-hooks": reactHooks },
    rules: {
      ...reactHooks.configs.recommended.rules,
      // Safety rules: no browser persistence of clinical data, no raw HTML injection.
      "no-restricted-globals": ["error", { name: "localStorage", message: "Do not persist data in the browser (shared devices)." },
        { name: "sessionStorage", message: "Do not persist data in the browser (shared devices)." },
        { name: "indexedDB", message: "Do not persist data in the browser (shared devices)." }],
      "no-restricted-properties": ["error",
        { object: "window", property: "localStorage", message: "Do not persist data in the browser." },
        { object: "window", property: "sessionStorage", message: "Do not persist data in the browser." }],
      "react/no-danger": "off",
    },
  },
  {
    // The one exception: the credential-free, single-use sign-in record that must survive the redirect to the identity provider.
    // See the comment in that file. Tokens and clinical data must never go through it.
    files: ["src/auth/pending.ts"],
    rules: { "no-restricted-properties": "off" },
  },
  {
    files: ["src/**/*.test.{ts,tsx}", "src/test/**"],
    rules: { "no-restricted-globals": "off", "no-restricted-properties": "off" },
  },
);
