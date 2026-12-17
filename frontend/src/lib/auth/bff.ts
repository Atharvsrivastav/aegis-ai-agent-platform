import { NextResponse } from "next/server";
import { z } from "zod";
import { AegisApiError } from "@/lib/api/client";
import { validateCsrfRequest } from "@/lib/auth/csrf";
import { isAuthenticatedSession } from "@/lib/auth/session";

const MAX_BFF_BODY_BYTES = 256 * 1024;
const uuidSchema = z.string().uuid();

export async function requireConsoleApiAuth(
  request?: Request,
): Promise<NextResponse | null> {
  if (request) {
    const csrf = validateCsrfRequest(request);
    if (!csrf.ok) {
      return NextResponse.json(
        { detail: csrf.reason ?? "Forbidden." },
        { status: 403 },
      );
    }
  }
  const authed = await isAuthenticatedSession();
  if (!authed) {
    return NextResponse.json({ detail: "Unauthorized." }, { status: 401 });
  }
  return null;
}

export async function parseBoundedJson(
  request: Request,
  maxBytes = MAX_BFF_BODY_BYTES,
): Promise<{ ok: true; data: unknown } | { ok: false; response: NextResponse }> {
  const contentLength = request.headers.get("content-length");
  if (contentLength && Number(contentLength) > maxBytes) {
    return {
      ok: false,
      response: NextResponse.json(
        { detail: "Request body exceeds size limit." },
        { status: 413 },
      ),
    };
  }
  const text = await request.text();
  if (Buffer.byteLength(text, "utf8") > maxBytes) {
    return {
      ok: false,
      response: NextResponse.json(
        { detail: "Request body exceeds size limit." },
        { status: 413 },
      ),
    };
  }
  try {
    return { ok: true, data: text ? JSON.parse(text) : {} };
  } catch {
    return {
      ok: false,
      response: NextResponse.json({ detail: "Invalid JSON body." }, { status: 400 }),
    };
  }
}

export function validateUuidParam(id: string): NextResponse | null {
  if (!uuidSchema.safeParse(id).success) {
    return NextResponse.json({ detail: "Invalid UUID identifier." }, { status: 422 });
  }
  return null;
}

export function handleBffError(err: unknown): NextResponse {
  if (err instanceof AegisApiError) {
    const headers =
      err.status === 429 && err.retryAfter
        ? { "Retry-After": err.retryAfter }
        : undefined;
    return NextResponse.json(
      { detail: err.detail },
      { status: err.status, headers },
    );
  }
  return NextResponse.json(
    { detail: "Unexpected console proxy error." },
    { status: 500 },
  );
}
