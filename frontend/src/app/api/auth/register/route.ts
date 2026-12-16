import { NextResponse } from "next/server";
import { z } from "zod";
import { AegisApiError, aegisFetch } from "@/lib/api/client";
import { parseBoundedJson } from "@/lib/auth/bff";
import { resolveClientIp, validateCsrfRequest } from "@/lib/auth/csrf";
import { hashClientIp, isConsoleAuthConfigured } from "@/lib/auth/session";

const MAX_REGISTER_BODY_BYTES = 4096;

const registerSchema = z.object({
  email: z.string().email().max(320),
  password: z.string().min(8).max(128),
  full_name: z.string().trim().min(1).max(120),
  organization_name: z.string().trim().min(2).max(120).optional(),
});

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

  const bodyRes = await parseBoundedJson(request, MAX_REGISTER_BODY_BYTES);
  if (!bodyRes.ok) return bodyRes.response;

  const parsed = registerSchema.safeParse(bodyRes.data);
  if (!parsed.success) {
    return NextResponse.json(
      { detail: parsed.error.issues[0]?.message ?? "Invalid registration input." },
      { status: 422 },
    );
  }

  const clientHash = hashClientIp(resolveClientIp(request));
  try {
    const user = await aegisFetch<{ id: string; email: string; full_name: string }>(
      "/api/v1/auth/register",
      {
        method: "POST",
        body: {
          ...parsed.data,
          client_hash: clientHash,
        },
        timeoutMs: 10_000,
      },
    );
    return NextResponse.json({ user }, { status: 201 });
  } catch (err) {
    if (err instanceof AegisApiError) {
      return NextResponse.json({ detail: err.detail }, { status: err.status });
    }
    return NextResponse.json(
      { detail: "Registration service unavailable." },
      { status: 503 },
    );
  }
}
