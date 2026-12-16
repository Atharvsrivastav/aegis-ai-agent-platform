import { NextResponse } from "next/server";
import { z } from "zod";
import { aegisFetch } from "@/lib/api/client";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
} from "@/lib/auth/bff";
import { getSessionHashFromCookies, type UserAuthSession } from "@/lib/auth/session";

const switchOrgSchema = z.object({
  organization_id: z.string().uuid(),
});

export async function POST(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  const sessionHash = await getSessionHashFromCookies();
  if (!sessionHash) {
    return NextResponse.json({ detail: "Unauthorized." }, { status: 401 });
  }

  try {
    const bodyRes = await parseBoundedJson(request, 4096);
    if (!bodyRes.ok) return bodyRes.response;

    const parsed = switchOrgSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: "Valid organization_id UUID is required." },
        { status: 422 },
      );
    }

    const updated = await aegisFetch<UserAuthSession>("/api/v1/auth/switch-organization", {
      method: "POST",
      headers: { "X-Session-Hash": sessionHash },
      body: { organization_id: parsed.data.organization_id },
      timeoutMs: 5_000,
    });
    return NextResponse.json(updated, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}
