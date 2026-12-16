import { NextResponse } from "next/server";
import { z } from "zod";
import { aegisFetch } from "@/lib/api/client";
import { parseBoundedJson } from "@/lib/auth/bff";
import {
  isTrustedProxyEnabled,
  resolveClientIp,
  validateCsrfRequest,
} from "@/lib/auth/csrf";
import {
  createSessionToken,
  hashClientIp,
  isConsoleAuthConfigured,
  persistServerSession,
  SESSION_COOKIE_NAME,
  SESSION_TTL_SECONDS,
  verifyOperatorPassphrase,
} from "@/lib/auth/session";

const MAX_LOGIN_BODY_BYTES = 4096;

const loginSchema = z.object({
  passphrase: z.string().min(1).max(512),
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
    return NextResponse.json({ detail: "Passphrase is required." }, { status: 422 });
  }

  const clientHash = hashClientIp(resolveClientIp(request));
  const passphraseOk = verifyOperatorPassphrase(parsed.data.passphrase);

  const rateRes = await aegisFetch<{
    allowed: boolean;
    retry_after_seconds: number;
    remaining_attempts: number;
  }>("/api/v1/console-auth/login-attempt", {
    method: "POST",
    body: { client_hash: clientHash, succeeded: passphraseOk },
    timeoutMs: 5_000,
  });

  if (!rateRes.allowed) {
    return NextResponse.json(
      { detail: "Too many failed login attempts. Try again later." },
      {
        status: 429,
        headers: { "Retry-After": String(Math.max(1, rateRes.retry_after_seconds)) },
      },
    );
  }

  if (!passphraseOk) {
    return NextResponse.json({ detail: "Invalid operator credentials." }, { status: 401 });
  }

  const { token, jti, expiresAtIso } = createSessionToken();
  await persistServerSession(jti, expiresAtIso);

  const response = NextResponse.json({ authenticated: true }, { status: 200 });
  response.cookies.set(SESSION_COOKIE_NAME, token, {
    httpOnly: true,
    sameSite: "lax",
    secure: shouldSetSecureCookie(request),
    path: "/",
    maxAge: SESSION_TTL_SECONDS,
  });
  return response;
}
