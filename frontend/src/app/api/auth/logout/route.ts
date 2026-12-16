import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { isTrustedProxyEnabled, validateCsrfRequest } from "@/lib/auth/csrf";
import { revokeServerSession, SESSION_COOKIE_NAME } from "@/lib/auth/session";

function shouldSetSecureCookie(request: Request): boolean {
  if (process.env.AEGIS_COOKIE_SECURE?.toLowerCase() === "true") return true;
  if (isTrustedProxyEnabled() && request.headers.get("x-forwarded-proto") === "https") {
    return true;
  }
  return request.url.startsWith("https://");
}

export async function POST(request: Request): Promise<NextResponse> {
  const csrf = validateCsrfRequest(request);
  if (!csrf.ok) {
    return NextResponse.json({ detail: csrf.reason ?? "Forbidden." }, { status: 403 });
  }

  const store = await cookies();
  const token = store.get(SESSION_COOKIE_NAME)?.value;
  await revokeServerSession(token);

  const response = NextResponse.json({ authenticated: false }, { status: 200 });
  response.cookies.set(SESSION_COOKIE_NAME, "", {
    httpOnly: true,
    sameSite: "lax",
    secure: shouldSetSecureCookie(request),
    path: "/",
    maxAge: 0,
  });
  return response;
}
