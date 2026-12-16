import { NextResponse } from "next/server";
import { z } from "zod";
import {
  createSessionToken,
  isConsoleAuthConfigured,
  SESSION_COOKIE_NAME,
  verifyOperatorPassphrase,
} from "@/lib/auth/session";

const loginSchema = z.object({
  passphrase: z.string().min(1),
});

export async function POST(request: Request): Promise<NextResponse> {
  if (!isConsoleAuthConfigured()) {
    return NextResponse.json(
      { detail: "Console authentication is not configured on the server." },
      { status: 503 },
    );
  }

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ detail: "Invalid JSON body." }, { status: 400 });
  }

  const parsed = loginSchema.safeParse(body);
  if (!parsed.success) {
    return NextResponse.json({ detail: "Passphrase is required." }, { status: 422 });
  }

  if (!verifyOperatorPassphrase(parsed.data.passphrase)) {
    return NextResponse.json({ detail: "Invalid operator credentials." }, { status: 401 });
  }

  const isHttps =
    request.headers.get("x-forwarded-proto") === "https" ||
    request.url.startsWith("https://");
  const token = createSessionToken();
  const response = NextResponse.json({ authenticated: true }, { status: 200 });
  response.cookies.set(SESSION_COOKIE_NAME, token, {
    httpOnly: true,
    sameSite: "lax",
    secure: isHttps,
    path: "/",
    maxAge: 60 * 60 * 12,
  });
  return response;
}
