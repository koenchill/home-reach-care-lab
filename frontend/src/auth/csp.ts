/** Content-Security-Policy for the built staff page.

The API's own header does not cover this document. Scripts, styles and connections stay on this origin, plus the identity
provider's token and revocation origins when the build names them (those are `fetch`, not navigation). A meta tag cannot
set `frame-ancestors`; the header form can, and the host still has to send it (OPS-8). The development server does not
apply this: Vite's client needs a websocket and an inline refresh preamble.
*/

/** Same value as the API's `permissions-policy` header. An empty allowlist disables the feature, including on this origin. */
export const PERMISSIONS_POLICY = "geolocation=(), camera=(), microphone=()";

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1"]);

function httpOrigin(value: string | undefined): string | null {
  if (!value?.trim()) return null;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  const local = LOCAL_HOSTS.has(url.hostname);
  if (url.protocol === "https:" || (url.protocol === "http:" && local)) return url.origin;
  return null;
}

export function contentSecurityPolicy(env: Record<string, string | undefined>, delivery: "header" | "meta" = "header"): string {
  const origins = [...new Set(
    ["VITE_OIDC_TOKEN_URL", "VITE_OIDC_REVOCATION_URL"].map((key) => httpOrigin(env[key])).filter((o): o is string => o !== null),
  )].sort();
  const directives = [
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self'",
    "font-src 'self'",
    `connect-src 'self'${origins.length ? ` ${origins.join(" ")}` : ""}`,
    "base-uri 'self'",
    "object-src 'none'",
    "form-action 'self'",
    "frame-src 'none'",
  ];
  if (delivery === "header") directives.push("frame-ancestors 'none'");
  return directives.join("; ");
}
