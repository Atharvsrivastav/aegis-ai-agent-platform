import { NextResponse } from "next/server";
import { z } from "zod";
import { AegisApiError, aegisFetch } from "@/lib/api/client";
import { parseBoundedJson } from "@/lib/auth/bff";
import {
  isTrustedProxyEnabled,
  resolveClientIp,
  validateCsrfRequest,
} from "@/lib/auth/csrf";
import {
  createSessionToken,
  hashClientIp,
  hashSessionId,
  isConsoleAuthConfigured,
  SESSION_COOKIE_NAME,
  SESSION_TTL_SECONDS,
  type UserAuthSession,
} from "@/lib/auth/session";

const MAX_LOGIN_BODY_BYTES = 4096;

const loginSchema = z.object({
  email: z.string().email().max(320),
  password: z.string().min(1).max(128),
});

function shouldSetSecureCookie(request: Request): boolean {
  if (process.env.AEGIS_COOKIE_SECURE?.toLowerCase() === "true") return true;
  if (isTrustedProxyEnabled() && request.headers.get("x-forwarded-proto") === "https") {
    return true;
  }
  return request.url.startsWith("https://");
}

export async function POST(request: Request): Promise<NextResponse> {
  if (!isConsoleAuthConfigured()) {
    return NextResponse.json(
      { detail: "Console authentication is not configured on the server." },
      { status: 503 },
    );
  }

  const csrf = validateCsrfRequest(request);
  if (!csrf.ok) {
    return NextResponse.json({ detail: csrf.reason ?? "Forbidden." }, { status: 403 });
  }

  const bodyRes = await parseBoundedJson(request, MAX_LOGIN_BODY_BYTES);
  if (!bodyRes.ok) return bodyRes.response;

  const parsed = loginSchema.safeParse(bodyRes.data);
  if (!parsed.success) {
    return NextResponse.json(
      { detail: "Valid email and password are required." },
      { status: 422 },
    );
  }

  const clientHash = hashClientIp(resolveClientIp(request));
  const { token, jti } = createSessionToken();
  const sessionHash = hashSessionId(jti);

  try {
    const authRes = await aegisFetch<UserAuthSession>("/api/v1/auth/login", {
      method: "POST",
      body: {
        email: parsed.data.email,
        password: parsed.data.password,
        session_id_hash: sessionHash,
        session_ttl_seconds: SESSION_TTL_SECONDS,
        client_hash: clientHash,
      },
      timeoutMs: 10_000,
    });

    const response = NextResponse.json(
      {
        authenticated: true,
        user: authRes.user,
        active_organization_id: authRes.active_organization_id,
        active_organization: authRes.active_organization,
        organizations: authRes.organizations,
      },
      { status: 200 },
    );
    response.cookies.set(SESSION_COOKIE_NAME, token, {
      httpOnly: true,
      sameSite: "lax",
      secure: shouldSetSecureCookie(request),
      path: "/",
      maxAge: SESSION_TTL_SECONDS,
    });
    return response;
  } catch (err) {
    if (err instanceof AegisApiError) {
      if (err.status === 429) {
        const retryAfter = err.retryAfter ?? "60";
        return NextResponse.json(
          { detail: err.detail || "Too many login attempts. Try again later." },
          { status: 429, headers: { "Retry-After": retryAfter } },
        );
      }
      if (err.status === 401) {
        return NextResponse.json({ detail: "Invalid email or password." }, { status: 401 });
      }
      return NextResponse.json({ detail: err.detail }, { status: err.status });
    }
    return NextResponse.json(
      { detail: "Authentication service unavailable." },
      { status: 503 },
    );
  }
}
