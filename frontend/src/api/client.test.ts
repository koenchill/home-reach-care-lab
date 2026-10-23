import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { ApiError, createClient, ENDPOINTS, newIdempotencyKey } from "./client";

const spec = JSON.parse(readFileSync(join(process.cwd(), "..", "docs", "openapi.json"), "utf8")) as {
  paths: Record<string, Record<string, { "x-pilot-only"?: boolean }>>;
};

describe("API contract", () => {
  it("every endpoint the UI calls exists in docs/openapi.json with the same method", () => {
    for (const [name, e] of Object.entries(ENDPOINTS)) {
      expect(spec.paths[e.path]?.[e.method], name).toBeDefined();
    }
  });

  it("the support-score endpoint is marked pilot-only in the contract", () => {
    expect(spec.paths[ENDPOINTS.supportScore.path]?.get?.["x-pilot-only"]).toBe(true);
  });
});

function client(res: () => Response | Promise<Response>, token: string | null = "tok") {
  const fetchImpl = vi.fn(async () => res());
  const onUnauthenticated = vi.fn();
  const c = createClient({ getToken: () => token, onUnauthenticated, fetchImpl: fetchImpl as unknown as typeof fetch });
  return { c, fetchImpl, onUnauthenticated };
}

describe("client", () => {
  it("asks for a later workspace page with an encoded cursor", async () => {
    const { c, fetchImpl } = client(() => new Response(JSON.stringify({ queue: [] }), { status: 200 }));
    await c.workspace("S 1&x");
    expect((fetchImpl.mock.calls[0] as unknown as [string])[0]).toBe("/api/v1/workspace?cursor=S%201%26x");
  });

  it("sends bearer auth, no cookies, no caching and a correlation id", async () => {
    const { c, fetchImpl } = client(() => new Response(JSON.stringify({ queue: [] }), { status: 200 }));
    await c.workspace();
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/workspace");
    expect(init.cache).toBe("no-store");
    expect(init.credentials).toBe("omit");
    const h = init.headers as Record<string, string>;
    expect(h.authorization).toBe("Bearer tok");
    expect(h["x-correlation-id"]).toMatch(/^ui-[0-9a-f]{16}$/);
  });

  it("booking sends the caller's idempotency key in the format the API accepts", async () => {
    const { c, fetchImpl } = client(() => new Response("{}", { status: 202 }));
    const key = newIdempotencyKey();
    expect(key).toMatch(/^[A-Za-z0-9-]{12,80}$/);
    await c.book({ referral_id: "S-101", clinician_id: "C-1", start: "2026-10-20T13:00:00+00:00", expected_referral_version: 3, rationale: "r" }, key);
    const init = (fetchImpl.mock.calls[0] as unknown as [string, RequestInit])[1];
    expect((init.headers as Record<string, string>)["idempotency-key"]).toBe(key);
    expect(init.method).toBe("POST");
  });

  it("maps the error envelope to ApiError and never leaks the body", async () => {
    const { c } = client(() => new Response(JSON.stringify({ error: { code: "version_conflict", message: "changed", requestId: "req-1", details: { current_version: 4 } } }), { status: 409 }));
    const e = await c.workspace().catch((x: unknown) => x);
    expect(e).toBeInstanceOf(ApiError);
    expect(e).toMatchObject({ code: "version_conflict", status: 409, requestId: "req-1", details: { current_version: 4 } });
  });

  it("reports a network failure distinctly and signals a 401", async () => {
    const down = createClient({ getToken: () => "t", fetchImpl: (() => Promise.reject(new TypeError("x"))) as unknown as typeof fetch });
    await expect(down.workspace()).rejects.toMatchObject({ code: "network_unavailable" });
    const { c, onUnauthenticated } = client(() => new Response(JSON.stringify({ error: { code: "authentication_required", message: "m", requestId: "r" } }), { status: 401 }));
    await expect(c.workspace()).rejects.toMatchObject({ status: 401 });
    expect(onUnauthenticated).toHaveBeenCalledOnce();
  });

  it("tolerates a non-JSON error body", async () => {
    const { c } = client(() => new Response("<html>bad gateway</html>", { status: 502 }));
    await expect(c.workspace()).rejects.toMatchObject({ code: "unknown_error", status: 502 });
  });

  it("encodes subject and grant ids placed in access paths, and sends reasons only as the named body field", async () => {
    const { c, fetchImpl } = client(() => new Response("{}", { status: 200 }));
    await c.suspend("a b/../c", "left");
    await c.restore("x@y");
    await c.approveRestore("x@y");
    await c.cancelRestore("x@y");
    await c.reviewBreakGlass("bg-000000000001", { outcome: "inappropriate", comment: "why" });
    const urls = fetchImpl.mock.calls.map((x) => (x as unknown as [string, RequestInit])[0]);
    expect(urls).toEqual([
      "/api/v1/access/subjects/a%20b%2F..%2Fc/suspend",
      "/api/v1/access/subjects/x%40y/restore",
      "/api/v1/access/subjects/x%40y/restore/approve",
      "/api/v1/access/subjects/x%40y/restore/cancel",
      "/api/v1/access/break-glass/bg-000000000001/review",
    ]);
    expect((fetchImpl.mock.calls[0] as unknown as [string, RequestInit])[1].body).toBe(JSON.stringify({ reason: "left" }));
  });

  it("encodes referral ids placed in the path", async () => {
    const { c, fetchImpl } = client(() => new Response("{}", { status: 200 }));
    await c.referral("S 1/../x");
    expect((fetchImpl.mock.calls[0] as unknown as [string])[0]).toBe("/api/v1/referrals/S%201%2F..%2Fx");
  });
});
