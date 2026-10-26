import { describe, expect, it } from "vitest";
import { PERMISSIONS_POLICY, contentSecurityPolicy } from "./csp";

const IDP = {
  VITE_OIDC_TOKEN_URL: "https://login.example.org/oauth/token",
  VITE_OIDC_REVOCATION_URL: "https://login.example.org/oauth/revoke",
  VITE_OIDC_AUTHORIZE_URL: "https://login.example.org/oauth/authorize",
};

describe("staff page content security policy", () => {
  it("keeps scripts and connections on this origin when no provider is configured", () => {
    const policy = contentSecurityPolicy({});
    expect(policy).toContain("script-src 'self'");
    expect(policy).toContain("connect-src 'self'");
    expect(policy).toContain("object-src 'none'");
    expect(policy).toContain("frame-ancestors 'none'");
    expect(policy).not.toContain("unsafe-inline");
    expect(policy).not.toContain('"');
  });

  it("allows the token and revocation origins, and not a cleartext or unparseable one", () => {
    const policy = contentSecurityPolicy({
      ...IDP,
      VITE_OIDC_TOKEN_URL: "https://login.example.org/oauth/token?x=1",
      VITE_OIDC_REVOCATION_URL: "http://idp.example.org/revoke",
    }, "meta");
    expect(policy).toContain("connect-src 'self' https://login.example.org");
    expect(policy).not.toContain("http://idp.example.org");
    expect(policy).not.toContain("authorize");
    expect(policy).not.toContain("frame-ancestors");
  });

  it("disables camera, microphone and location, matching the API header", () => {
    expect(PERMISSIONS_POLICY).toBe("geolocation=(), camera=(), microphone=()");
    expect(PERMISSIONS_POLICY).not.toContain('"');
    expect(PERMISSIONS_POLICY).not.toContain("*");
  });

  it("allows a localhost provider for a local drill, once", () => {
    const policy = contentSecurityPolicy({
      VITE_OIDC_TOKEN_URL: "http://127.0.0.1:8080/token",
      VITE_OIDC_REVOCATION_URL: "http://127.0.0.1:8080/revoke",
    });
    expect(policy).toContain("connect-src 'self' http://127.0.0.1:8080");
    expect(policy.match(/127\.0\.0\.1:8080/g)).toHaveLength(1);
  });
});
