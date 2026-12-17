import { describe, expect, it, vi, beforeEach } from "vitest";
import { AegisApiError } from "@/lib/api/client";
import { handleBffError } from "@/lib/auth/bff";

describe("M8.1 BFF Retry-After propagation", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("handleBffError forwards dynamic Retry-After on 429", async () => {
    const err = new AegisApiError(429, "Rate limit exceeded", "42");
    const res = handleBffError(err);
    expect(res.status).toBe(429);
    expect(res.headers.get("Retry-After")).toBe("42");
    const json = (await res.json()) as { detail: string };
    expect(json.detail).toBe("Rate limit exceeded");
  });

  it("login route forwards backend Retry-After instead of hardcoding 60", async () => {
    vi.resetModules();
    process.env.AEGIS_CONSOLE_ACCESS_SECRET = "test-console-secret-for-vitest-1234";
    vi.doMock("@/lib/auth/csrf", async () => {
      const actual = await vi.importActual<typeof import("@/lib/auth/csrf")>(
        "@/lib/auth/csrf",
      );
      return {
        ...actual,
        validateCsrfRequest: () => ({ ok: true }),
      };
    });
    vi.doMock("@/lib/auth/session", async () => {
      const actual = await vi.importActual<typeof import("@/lib/auth/session")>(
        "@/lib/auth/session",
      );
      return {
        ...actual,
        isConsoleAuthConfigured: () => true,
        shouldSetSecureCookie: () => false,
      };
    });
    vi.doMock("@/lib/auth/token", async () => {
      const actual = await vi.importActual<typeof import("@/lib/auth/token")>(
        "@/lib/auth/token",
      );
      return {
        ...actual,
        createSessionToken: () => ({ token: "signed-token", jti: "jti-123" }),
        hashSessionId: () => "hashed-id",
      };
    });
    vi.doMock("@/lib/api/client", async () => {
      const actual = await vi.importActual<typeof import("@/lib/api/client")>("@/lib/api/client");
      return {
        ...actual,
        aegisFetch: vi.fn().mockRejectedValue(
          new actual.AegisApiError(429, "Too many attempts", "17"),
        ),
      };
    });

    const { POST } = await import("@/app/api/auth/login/route");
    const req = new Request("http://localhost:3000/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email: "user@example.com",
        password: "StrongPassword!123",
      }),
    });
    const res = await POST(req);
    expect(res.status).toBe(429);
    expect(res.headers.get("Retry-After")).toBe("17");
  });
});
