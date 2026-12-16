import { NextResponse } from "next/server";
import { isAuthenticatedSession } from "@/lib/auth/session";
import { AegisApiError } from "@/lib/api/client";

export async function requireConsoleApiAuth(): Promise<NextResponse | null> {
  const authed = await isAuthenticatedSession();
  if (!authed) {
    return NextResponse.json({ detail: "Unauthorized." }, { status: 401 });
  }
  return null;
}

export function handleBffError(err: unknown): NextResponse {
  if (err instanceof AegisApiError) {
    return NextResponse.json({ detail: err.detail }, { status: err.status });
  }
  return NextResponse.json(
    { detail: "Unexpected console proxy error." },
    { status: 500 },
  );
}
