import fs from "node:fs";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { parseBoundedJson, validateUuidParam } from "@/lib/auth/bff";
import { resolveClientIp, validateCsrfRequest } from "@/lib/auth/csrf";

function collectBffRoutes(dir: string): string[] {
  const results: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...collectBffRoutes(full));
    } else if (entry.name === "route.ts") {
      results.push(full);
    }
  }
  return results;
}

describe("CSRF, proxy, and BFF hardening", () => {
  const origProxy = process.env.AEGIS_TRUSTED_PROXY;
  const origHosts = process.env.AEGIS_ALLOWED_HOSTS;
  const origOrigin = process.env.AEGIS_APP_ORIGIN;

  afterEach(() => {
    process.env.AEGIS_TRUSTED_PROXY = origProxy;
    process.env.AEGIS_ALLOWED_HOSTS = origHosts;
    process.env.AEGIS_APP_ORIGIN = origOrigin;
  });

  it("rejects missing Origin, mismatched Origin, and untrusted Host on mutations", () => {
    const missingOrigin = new Request("http://localhost:3000/api/console/agents", {
      method: "POST",
      headers: { host: "localhost:3000" },
    });
    expect(validateCsrfRequest(missingOrigin).ok).toBe(false);

    const crossOrigin = new Request("http://localhost:3000/api/console/agents", {
      method: "POST",
      headers: { host: "localhost:3000", origin: "https://evil.example" },
    });
    expect(validateCsrfRequest(crossOrigin).ok).toBe(false);

    process.env.AEGIS_ALLOWED_HOSTS = "console.aegis.local";
    const badHost = new Request("http://localhost:3000/api/console/agents", {
      method: "POST",
      headers: { host: "localhost:3000", origin: "http://localhost:3000" },
    });
    expect(validateCsrfRequest(badHost).ok).toBe(false);
    delete process.env.AEGIS_ALLOWED_HOSTS;

    const sameOrigin = new Request("http://localhost:3000/api/console/agents", {
      method: "POST",
      headers: { host: "localhost:3000", origin: "http://localhost:3000" },
    });
    expect(validateCsrfRequest(sameOrigin).ok).toBe(true);
  });

  it("ignores x-forwarded-for unless AEGIS_TRUSTED_PROXY=true", () => {
    process.env.AEGIS_TRUSTED_PROXY = "false";
    const req = new Request("http://localhost:3000/api/auth/login", {
      method: "POST",
      headers: { "x-forwarded-for": "203.0.113.99" },
    });
    expect(resolveClientIp(req)).toBe("direct-local-client");

    process.env.AEGIS_TRUSTED_PROXY = "true";
    expect(resolveClientIp(req)).toBe("203.0.113.99");
  });

  it("enforces body size limits and UUID validation", async () => {
    const oversized = new Request("http://localhost:3000/api/console/agents", {
      method: "POST",
      body: JSON.stringify({ data: "x".repeat(5000) }),
    });
    const res = await parseBoundedJson(oversized, 1024);
    expect(res.ok).toBe(false);
    if (!res.ok) expect(res.response.status).toBe(413);

    const badJson = new Request("http://localhost:3000/api/console/agents", {
      method: "POST",
      body: "{bad",
    });
    const badRes = await parseBoundedJson(badJson);
    expect(badRes.ok).toBe(false);
    if (!badRes.ok) expect(badRes.response.status).toBe(400);

    expect(validateUuidParam("not-a-uuid")?.status).toBe(422);
    expect(validateUuidParam("11111111-1111-4111-8111-111111111111")).toBeNull();
  });

  it("requires requireConsoleApiAuth(request) on every /api/console/** route", () => {
    const consoleApiDir = path.resolve(__dirname, "..", "app", "api", "console");
    const routes = collectBffRoutes(consoleApiDir);
    expect(routes.length).toBeGreaterThanOrEqual(10);
    for (const routeFile of routes) {
      const content = fs.readFileSync(routeFile, "utf8");
      expect(content).toContain("requireConsoleApiAuth(request)");
    }
  });
});
