/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv, type Plugin } from "vite";
import { PERMISSIONS_POLICY, contentSecurityPolicy } from "./src/auth/csp.ts";

/** Content-Security-Policy applies to the production build and to `vite preview`, not the dev server (Vite's client needs a websocket). Permissions-Policy is sent on the dev server too. */
function staffCsp(env: Record<string, string>): Plugin {
  const header = contentSecurityPolicy(env, "header");
  const meta = contentSecurityPolicy(env, "meta");
  return {
    name: "staff-csp",
    transformIndexHtml: {
      order: "pre",
      handler(html, ctx) {
        if (ctx.server) return html;
        const tags = [
          `    <meta http-equiv="Content-Security-Policy" content="${meta}" />`,
          `    <meta http-equiv="Permissions-Policy" content="${PERMISSIONS_POLICY}" />`,
        ];
        return html.replace("</head>", `${tags.join("\n")}\n  </head>`);
      },
    },
    configureServer(server) {
      server.middlewares.use((_req, res, next) => {
        res.setHeader("Permissions-Policy", PERMISSIONS_POLICY);
        next();
      });
    },
    configurePreviewServer(server) {
      server.middlewares.use((_req, res, next) => {
        res.setHeader("Content-Security-Policy", header);
        res.setHeader("Permissions-Policy", PERMISSIONS_POLICY);
        next();
      });
    },
  };
}

export default defineConfig(({ mode }) => ({
  plugins: [react(), staffCsp(loadEnv(mode, process.cwd(), "VITE_"))],
  server: {
    port: 5173,
    // Development only: the API is served by the backend; the browser never talks to another origin.
    proxy: { "/api": "http://127.0.0.1:8000", "/healthz": "http://127.0.0.1:8000" },
  },
  build: { sourcemap: false },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
  },
}));
